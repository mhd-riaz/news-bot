"""POC.6: association rules on named entities, and follow-up links, on the saved fresh snapshot.

Build the throwaway environment once with `sh poc/poc6_env.sh`. Then, from ml/, with
NEWS_ENV_FILE=/nonexistent/x.env:
  artifacts/poc/poc-6/env/venv/bin/python poc/poc6_rules.py trial --output artifacts/poc/poc-6/<commit>/trial
  artifacts/poc/poc-6/env/venv/bin/python poc/poc6_rules.py sheets --source artifacts/poc/poc-6/<commit>/trial \
      --output artifacts/poc/poc-6/<commit>/sheets
It reads saved files only: the snapshot's documents, groups.json and tfidf.npz, and POC.0's private V4
topics. spaCy reads article text in memory; nothing here prints text, and the trial saves none. Entity
names (derived data), rules, links and the grading sheets stay private under ml/artifacts/poc/poc-6/<commit>/.
No network is allowed. mlxtend and en_core_web_sm load only inside the steps that need them, so CI's
locked environment can import this file for the tests.

All counts are exact integers. For baskets n and items A and B: support = count(A, B) / n,
confidence(A => B) = count(A, B) / count(A), lift = count(A, B) * n / (count(A) * count(B)), and
support * lift = count(A, B) ** 2 / (count(A) * count(B)).
"""

from __future__ import annotations

import argparse
import contextlib
import csv
import hashlib
import io
import json
import os
import re
import resource
import socket
import subprocess
import sys
import time
import unicodedata
from collections import Counter, defaultdict
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from fractions import Fraction
from importlib.metadata import PackageNotFoundError, version
from pathlib import Path
from typing import Callable
from unittest.mock import patch
from zoneinfo import ZoneInfo

import numpy as np
from scipy import sparse
from threadpoolctl import threadpool_limits

sys.path.insert(0, str(Path(__file__).resolve().parent))
import harness  # noqa: E402
from newsrec.data import digest  # noqa: E402
from poc3_clusters import machine_details  # noqa: E402

HERE = Path(__file__).resolve()
ML = HERE.parents[1]
OUTPUT_ROOT = ML / "artifacts/poc/poc-6"
SNAPSHOT = ML / "artifacts/recommender/poc-20261207T171019Z"
TOPICS = ML / "artifacts/poc/poc-0/362afea/topics/topics.json"
EXPECTED = {
    "documents.jsonl": "8a32304d5d9b7d404468aff717168643be4afb0af0821314beb8498649e6efe1",
    "groups.json": "94494e52d343ebb883fa8e4d764e0a0efcffeb57b89f5607604487bce0500899",
    "tfidf.npz": "5c3db6490ef985b8945b093ec67fb79204935a83ebda6fe2e0f79c498023a968",
    "topics.json": "eee3cb5cc15ddb47e4404dce9ee1896b434c8e45b69a46158e5015275fe7314c",
}
SEED, ACCEPTANCE_SEED = 20261207, 20260823
THREADS, RUNS = 4, 3
NER_PROCESSES, NER_BATCH = 4, 64
MODEL = "en_core_web_sm"
EXTRAS = {"mlxtend": "0.25.0", MODEL: "3.8.0"}
KEEP_LABELS = frozenset({"PERSON", "NORP", "FAC", "ORG", "GPE", "LOC", "PRODUCT", "EVENT", "WORK_OF_ART", "LAW"})
DROP_LABELS = frozenset({"DATE", "TIME", "PERCENT", "MONEY", "QUANTITY", "ORDINAL", "CARDINAL", "LANGUAGE"})
MAX_SUPPORT = Fraction(1, 5)  # an item in more than 20% of baskets is dropped
MIN_SUPPORT = Fraction(1, 500)  # 0.002: an item or pair needs at least this share of baskets
COSINE_CUT = 0.60
TOP_RULES, LINK_SAMPLE, SUBSET = 50, 30, 30_000
TIME_LIMIT_SECONDS = 60.0
WINDOW_DAYS = 7
SEED_DAYS = tuple(date(2026, 11, day) for day in range(24, 30))
INDIA = ZoneInfo("Asia/Kolkata")
UNSORTED = "unsorted"
STEPS = ("prepare", "subset", "full", "followups")
CODE = ("poc/poc6_rules.py", "poc/poc6-requirements.txt", "poc/poc6_env.sh", "poc/harness.py",
        "poc/poc3_clusters.py", "src/newsrec/data.py", "uv.lock")
LIBRARIES = ("numpy", "scipy", "pandas", "spacy", "threadpoolctl")
FORMULA_STARTS = ("=", "+", "-", "@")
RULE_FIELDS = ("rule_code", "rule", "grade", "note")
STORY_FIELDS = ("headline", "publisher", "published_at", "display")
LINK_FIELDS = ("link_code", *(f"{field}_{side}" for side in ("first", "later") for field in STORY_FIELDS),
               "grade", "note")
GRADE_DATE = "2026-12-17"


def installed(package: str) -> str | None:
    try:
        return version(package)
    except PackageNotFoundError:
        return None


STARTUP = {**harness.provenance(*LIBRARIES), **machine_details(),
           "extras": {name: installed(name) for name in EXTRAS}, "python_prefix": sys.prefix,
           "code_sha256": {name: digest(ML / name) for name in CODE},
           "seed": SEED, "threads": THREADS}
SAME_IN_EVERY_RUN = ("commit", "code_sha256", "python", *LIBRARIES, "extras", "python_prefix",
                     "platform", "machine", "cpu_count", "seed", "threads")


def rules_record() -> dict:
    return {"seed": SEED, "threads": THREADS, "runs": RUNS, "ner_processes": NER_PROCESSES,
            "ner_batch": NER_BATCH, "model": MODEL, "extras": EXTRAS, "keep_labels": sorted(KEEP_LABELS),
            "drop_labels": sorted(DROP_LABELS), "max_support": str(MAX_SUPPORT), "min_support": str(MIN_SUPPORT),
            "cosine_cut": COSINE_CUT, "top_rules": TOP_RULES, "link_sample": LINK_SAMPLE, "subset": SUBSET,
            "time_limit_seconds": TIME_LIMIT_SECONDS, "window_days": WINDOW_DAYS,
            "seed_days": [day.isoformat() for day in SEED_DAYS]}


# --- guards -----------------------------------------------------------------------------------------

def require_no_env_file() -> None:
    value = os.environ.get("NEWS_ENV_FILE")
    if value != "/nonexistent/x.env" or Path(value).exists():
        raise RuntimeError("set NEWS_ENV_FILE=/nonexistent/x.env")


def require_development_seed() -> None:
    if SEED == ACCEPTANCE_SEED:
        raise RuntimeError("the acceptance seed must never be used in a POC")


def require_extras() -> None:
    if STARTUP["extras"] != EXTRAS:
        raise RuntimeError("run inside the POC.6 environment that poc/poc6_env.sh builds")


def ensure_clean() -> None:
    if (STARTUP["code_changed_since_commit"] is not False
            or harness._git("status", "--porcelain") != ""
            or harness._git("rev-parse", "HEAD") != STARTUP["commit"]):
        raise RuntimeError("commit the code and use a clean, unchanged worktree")
    if any(digest(ML / name) != expected for name, expected in STARTUP["code_sha256"].items()):
        raise RuntimeError("code changed after process startup")


@contextlib.contextmanager
def offline():
    def refuse(*_args, **_kwargs):
        raise RuntimeError("POC.6 is offline; network and database connections are forbidden")

    with (patch.object(socket.socket, "connect", refuse),
          patch.object(socket.socket, "connect_ex", refuse),
          patch.object(socket, "create_connection", refuse)):
        yield


def private_path(path: Path) -> Path:
    path, root = path.resolve(), OUTPUT_ROOT.resolve()
    commit = STARTUP["commit"]
    if (not commit or not path.is_relative_to(root) or path == root
            or path.relative_to(root).parts[0] != commit[:7]):
        raise ValueError("output must be inside ml/artifacts/poc/poc-6/<current commit>/")
    return path


def output_directory(path: Path) -> Path:
    path = private_path(path)
    if path.exists():
        raise FileExistsError(path)
    return path


def source_path(path: Path) -> Path:
    """A saved trial folder from any commit, as long as it is inside ml/artifacts/poc/poc-6/<commit>/."""
    path, root = path.resolve(), OUTPUT_ROOT.resolve()
    if not path.is_relative_to(root) or len(path.relative_to(root).parts) < 2:
        raise ValueError("the source must be inside ml/artifacts/poc/poc-6/<commit>/")
    return path


def save(path: Path, value: object) -> None:
    with private_path(path).open("x", encoding="utf-8") as stream:
        json.dump(value, stream, sort_keys=True, ensure_ascii=True, allow_nan=False)
        stream.write("\n")
    path.chmod(0o600)


def load(path: Path) -> object:
    return json.loads(path.read_text(encoding="utf-8"))


def json_sha256(value: object) -> str:
    return hashlib.sha256(json.dumps(value, sort_keys=True, ensure_ascii=True, allow_nan=False).encode()).hexdigest()


def array_sha256(*arrays: np.ndarray) -> str:
    result = hashlib.sha256()
    for array in arrays:
        little = np.ascontiguousarray(array).astype(array.dtype.newbyteorder("<"), copy=False)
        result.update(f"{little.dtype.str}:{little.shape}".encode())
        result.update(little.tobytes())
    return result.hexdigest()


def peak_memory() -> dict:
    """Highest memory held, in bytes (macOS reports bytes, Linux kilobytes), by this process and its children."""
    scale = 1 if sys.platform == "darwin" else 1024
    return {"self": int(resource.getrusage(resource.RUSAGE_SELF).ru_maxrss * scale),
            "children": int(resource.getrusage(resource.RUSAGE_CHILDREN).ru_maxrss * scale)}


# --- inputs ------------------------------------------------------------------------------------------

@dataclass(frozen=True)
class Inputs:
    snapshot: Path
    topics: Path
    expected: dict[str, str] | None  # None only for made-up rehearsal inputs

    def files(self) -> dict[str, Path]:
        return {"documents.jsonl": self.snapshot / "documents.jsonl", "groups.json": self.snapshot / "groups.json",
                "tfidf.npz": self.snapshot / "tfidf.npz", "topics.json": self.topics}

    def hashes(self) -> dict[str, str]:
        found = {name: digest(path) for name, path in self.files().items()}
        if self.expected is not None and found != self.expected:
            raise ValueError("an input file differs from its pinned SHA-256")
        return found


REAL = Inputs(SNAPSHOT, TOPICS, EXPECTED)


def read_inputs(inputs: Inputs) -> tuple[list[dict], list[str], dict[str, str], dict[str, str]]:
    hashes = inputs.hashes()
    files = inputs.files()
    rows = [json.loads(line) for line in files["documents.jsonl"].read_text(encoding="utf-8").splitlines()]
    ids = [row["id"] for row in rows]
    groups = load(files["groups.json"])
    topics = {row["id"]: row["topic"] for row in load(files["topics.json"])}
    if len(set(ids)) != len(ids) or not isinstance(groups, list) or len(groups) != len(rows):
        raise ValueError("the snapshot's stories and groups do not line up")
    if set(topics) != set(ids):
        raise ValueError("the V4 topics file does not hold exactly the snapshot's stories")
    if inputs.hashes() != hashes:
        raise ValueError("an input file changed while it was read")
    return rows, groups, topics, hashes


def verified_time(row: dict) -> datetime | None:
    """A verified, time-zone-aware publication time; anything else is no date."""
    value = row.get("published_at")
    if row.get("date_verified") is not True or not isinstance(value, str):
        return None
    try:
        moment = datetime.fromisoformat(value)
    except ValueError:
        return None
    return moment if moment.utcoffset() is not None else None


def micros(moment: datetime) -> int:
    return (moment - datetime(1970, 1, 1, tzinfo=UTC)) // timedelta(microseconds=1)


# --- names and baskets -------------------------------------------------------------------------------

def clean_name(text: str) -> str | None:
    """The fixed cleaning order; a name needs at least 2 characters and one letter."""
    name = unicodedata.normalize("NFKC", text).casefold().replace("\u2019", "'").strip()
    name = re.sub(r"'s$", "", name)
    name = re.sub(r"^the\s+", "", name)
    name = name.replace(".", "")
    name = re.sub(r"\s+", " ", name)
    name = re.sub(r"^\W+|\W+$", "", name)
    return name if len(name) >= 2 and re.search(r"[^\W\d_]", name) else None


def own_names(row: dict) -> set[str]:
    return {name for name in (clean_name(str(row.get("publisher") or "")),
                              clean_name(str(row.get("source_name") or ""))) if name}


def story_names(entities: list[list[str]], own: set[str]) -> set[str]:
    cleaned = []
    for text, label in entities:
        if label in DROP_LABELS:
            continue
        if label not in KEEP_LABELS:
            raise ValueError(f"unknown entity label {label!r}")
        name = clean_name(text)
        if name is not None:
            cleaned.append((name, label))
    longer = {name for name, label in cleaned if label == "PERSON" and " " in name}
    names = set()
    for name, label in cleaned:
        if label == "PERSON" and " " not in name:
            matches = [person for person in longer if person.rsplit(" ", 1)[-1] == name]
            if len(matches) == 1:
                name = matches[0]
        if name not in own:
            names.add(name)
    return names


def article_baskets(rows: list[dict], entities: list[list[list[str]]], topics: dict[str, str]) -> list[list[str]]:
    baskets = []
    for row, found in zip(rows, entities, strict=True):
        items = {f"ent:{name}" for name in story_names(found, own_names(row))}
        if topics[row["id"]] != UNSORTED:
            items.add(f"topic:{topics[row['id']]}")
        baskets.append(sorted(items))
    return baskets


def find_entities(texts: list[str]) -> tuple[list[list[list[str]]], dict]:
    import spacy

    nlp = spacy.load(MODEL)
    labels = set(nlp.get_pipe("ner").labels)
    if nlp.meta.get("version") != EXTRAS[MODEL] or labels != KEEP_LABELS | DROP_LABELS:
        raise RuntimeError("the spaCy model or its entity labels differ from the fixed ones")
    found = [[[entity.text, entity.label_] for entity in doc.ents]
             for doc in nlp.pipe(texts, batch_size=NER_BATCH, n_process=NER_PROCESSES)]
    return found, {"pipeline": nlp.pipe_names, "model_version": nlp.meta["version"], "labels": sorted(labels)}


def story_text(row: dict) -> str:
    return f"{row.get('title') or ''}\n\n{row.get('text') or ''}"


# --- article rules -----------------------------------------------------------------------------------

def over_max(count: int, baskets: int) -> bool:
    return count * MAX_SUPPORT.denominator > baskets * MAX_SUPPORT.numerator


def at_floor(count: int, baskets: int) -> bool:
    return count * MIN_SUPPORT.denominator >= baskets * MIN_SUPPORT.numerator


def exact_count(support: float, baskets: int) -> int:
    value = float(support) * baskets
    count = round(value)
    if abs(value - count) > 1e-6:
        raise ValueError("an FP-Growth support is not a whole number of baskets")
    return int(count)


def frequent_pairs(baskets: list[list[str]], kept: dict[str, int], fpgrowth: Callable | None = None
                   ) -> dict[tuple[str, str], int]:
    """FP-Growth (max_len=2) on a one-hot table of the kept items, read back as exact counts."""
    if not kept:
        return {}
    import pandas as pd

    if fpgrowth is None:
        from mlxtend.frequent_patterns import fpgrowth
    columns = sorted(kept)
    position = {item: k for k, item in enumerate(columns)}
    table = np.zeros((len(baskets), len(columns)), dtype=bool)
    for row, basket in enumerate(baskets):
        for item in basket:
            k = position.get(item)
            if k is not None:
                table[row, k] = True
    found = fpgrowth(pd.DataFrame(table, columns=columns), min_support=float(MIN_SUPPORT),
                     use_colnames=True, max_len=2)
    singles, pairs = {}, {}
    for support, itemset in zip(found["support"], found["itemsets"], strict=True):
        items = tuple(sorted(itemset))
        count = exact_count(support, len(baskets))
        if len(items) == 1:
            singles[items[0]] = count
        elif len(items) == 2:
            pairs[items] = count
        else:
            raise ValueError("FP-Growth returned an itemset longer than two")
    if singles != kept or not all(at_floor(count, len(baskets)) for count in pairs.values()):
        raise ValueError("FP-Growth's items or pairs differ from the exact cutoffs")
    return pairs


def mine_rules(baskets: list[list[str]], fpgrowth: Callable | None = None) -> dict:
    n = len(baskets)
    counts = Counter(item for basket in baskets for item in basket)
    kept = {item: count for item, count in counts.items() if not over_max(count, n) and at_floor(count, n)}
    pairs = frequent_pairs(baskets, kept, fpgrowth)
    rules = []
    for (a, b), both in sorted(pairs.items()):
        if both * n > kept[a] * kept[b]:  # lift > 1, the same for both directions
            rules.append({"left": a, "right": b, "both": both, "left_count": kept[a], "right_count": kept[b]})
            rules.append({"left": b, "right": a, "both": both, "left_count": kept[b], "right_count": kept[a]})
    rules.sort(key=lambda rule: (rule["left"], rule["right"]))
    return {"baskets": n, "distinct_items": len(counts),
            "above_max": sorted(item for item, count in counts.items() if over_max(count, n)),
            "frequent_items": dict(sorted(kept.items())), "frequent_pairs": len(pairs), "rules": rules}


def score(rule: dict) -> Fraction:
    """support x lift, which equals confidence(A => B) x confidence(B => A)."""
    return Fraction(rule["both"] ** 2, rule["left_count"] * rule["right_count"])


def top_rules(rules: list[dict], count: int = TOP_RULES) -> tuple[list[dict], int]:
    """One direction per pair (the higher confidence, then the alphabetically first left side), best first."""
    chosen: dict[tuple[str, str], dict] = {}
    for rule in rules:
        pair = (min(rule["left"], rule["right"]), max(rule["left"], rule["right"]))
        other = chosen.get(pair)
        if other is None or (rule["left_count"], rule["left"]) < (other["left_count"], other["left"]):
            chosen[pair] = rule
    ranked = sorted(chosen.values(), key=lambda rule: (-score(rule), -rule["both"], rule["left"], rule["right"]))
    return ranked[:count], len(ranked)


def subset_positions(total: int, size: int = SUBSET) -> list[int]:
    return sorted(int(k) for k in np.random.default_rng(SEED).choice(total, size=size, replace=False))


# --- follow-up rules and links -----------------------------------------------------------------------

@dataclass(frozen=True)
class Group:
    id: str
    first: int  # snapshot position of the group's first story
    time: datetime
    day: date


def group_table(ids: list[str], groups: list[str], times: list[datetime | None]) -> dict[str, Group]:
    """Groups with at least one verified story: earliest verified time, its India date and first story."""
    best: dict[str, tuple[tuple[datetime, str], int]] = {}
    for position, (story, group, moment) in enumerate(zip(ids, groups, times, strict=True)):
        if moment is None:
            continue
        key = (moment, story)
        if group not in best or key < best[group][0]:
            best[group] = (key, position)
    return {group: Group(group, position, key[0], key[0].astimezone(INDIA).date())
            for group, (key, position) in sorted(best.items())}


def group_names(baskets: list[list[str]], groups: list[str]) -> dict[str, frozenset[str]]:
    names: defaultdict[str, set[str]] = defaultdict(set)
    for basket, group in zip(baskets, groups, strict=True):
        names[group].update(item[4:] for item in basket if item.startswith("ent:"))
    return {group: frozenset(found) for group, found in names.items()}


def incidence(rows: list[frozenset[str]], column: dict[str, int]) -> sparse.csr_matrix:
    indptr, indices = [0], []
    for names in rows:
        indices.extend(sorted(column[name] for name in names))
        indptr.append(len(indices))
    data = np.ones(len(indices), dtype=np.int32)
    return sparse.csr_matrix((data, np.array(indices, dtype=np.int32), np.array(indptr, dtype=np.int64)),
                             shape=(len(rows), len(column)))


def binary(matrix: sparse.spmatrix) -> sparse.csr_matrix:
    matrix = matrix.tocsr()
    matrix.eliminate_zeros()
    matrix.data = np.ones_like(matrix.data, dtype=np.int32)
    return matrix


def frequent_columns(counts: np.ndarray, baskets: int) -> np.ndarray:
    counts = counts.astype(np.int64)
    keep = ((counts * MAX_SUPPORT.denominator <= baskets * MAX_SUPPORT.numerator)
            & (counts * MIN_SUPPORT.denominator >= baskets * MIN_SUPPORT.numerator))
    return np.flatnonzero(keep).astype(np.int64)


def followups(table: dict[str, Group], names: dict[str, frozenset[str]], tfidf: sparse.csr_matrix
              ) -> tuple[dict, dict]:
    """C6(b) with names only: seed baskets, exact t0 => t1 pair counts, then links at cosine >= 0.60."""
    dated = sorted(table)
    vocabulary = sorted(set().union(*(names.get(group, frozenset()) for group in dated)))
    column = {name: k for k, name in enumerate(vocabulary)}
    incident = incidence([names.get(group, frozenset()) for group in dated], column)
    row_of = {group: k for k, group in enumerate(dated)}
    by_day: defaultdict[date, list[str]] = defaultdict(list)
    for group in dated:
        by_day[table[group].day].append(group)
    seed_ids, t0_blocks, t1_blocks, later_lists = [], [], [], []
    for day in SEED_DAYS:
        seeds = by_day.get(day, [])
        later = [group for k in range(1, WINDOW_DAYS + 1) for group in by_day.get(day + timedelta(days=k), [])]
        seed_rows = incident[[row_of[group] for group in seeds]]
        later_rows = incident[[row_of[group] for group in later]]
        shares = binary(seed_rows @ later_rows.T)
        seed_ids.extend(seeds)
        later_lists.append(later)
        t0_blocks.append(binary(seed_rows))
        t1_blocks.append(binary(shares @ later_rows))
    seeds_total = len(seed_ids)
    t0 = sparse.vstack(t0_blocks, format="csr")
    t1 = sparse.vstack(t1_blocks, format="csr")
    t0_counts = np.asarray(t0.sum(axis=0)).ravel().astype(np.int64)
    t1_counts = np.asarray(t1.sum(axis=0)).ravel().astype(np.int64)
    f0, f1 = frequent_columns(t0_counts, seeds_total), frequent_columns(t1_counts, seeds_total)
    together = (t0[:, f0].T.astype(np.int64) @ t1[:, f1].astype(np.int64)).tocoo()
    left, right, both = f0[together.row], f1[together.col], together.data.astype(np.int64)
    keep = ((both * MIN_SUPPORT.denominator >= seeds_total * MIN_SUPPORT.numerator)
            & (both * seeds_total > t0_counts[left] * t1_counts[right]))  # lift > 1, in exact integers
    order = np.lexsort((right[keep], left[keep]))
    left, right, both = left[keep][order], right[keep][order], both[keep][order]
    allowed = sparse.csr_matrix((np.ones(len(left), dtype=np.int8), (left, right)),
                                shape=(len(vocabulary), len(vocabulary)))
    links = []
    for day, later in zip(SEED_DAYS, later_lists, strict=True):
        seeds = by_day.get(day, [])
        if not seeds or not later:
            continue
        cosine = (tfidf[[table[group].first for group in seeds]]
                  @ tfidf[[table[group].first for group in later]].T).tocoo()
        values = cosine.data.astype(np.float64)  # the float32 product, widened before the comparison
        alike = values >= COSINE_CUT
        for i, j, value in zip(cosine.row[alike], cosine.col[alike], values[alike], strict=True):
            seed, other = seeds[i], later[j]
            a = sorted(column[name] for name in names.get(seed, frozenset()))
            b = sorted(column[name] for name in names.get(other, frozenset()))
            matched = allowed[a][:, b].tocoo() if a and b else None
            if matched is None or matched.nnz == 0:
                continue
            links.append({"seed": seed, "later": other, "cosine": float(value),
                          "seed_story": table[seed].first, "later_story": table[other].first,
                          "seed_us": micros(table[seed].time), "later_us": micros(table[other].time),
                          "seed_day": table[seed].day.isoformat(), "later_day": table[other].day.isoformat(),
                          "rules": sorted([vocabulary[a[r]], vocabulary[b[c]]]
                                          for r, c in zip(matched.row, matched.col, strict=True))})
    links.sort(key=lambda link: (link["seed"], link["later"]))
    return {"groups_with_day": len(dated), "seeds": len(seed_ids), "seed_ids_sha256": json_sha256(sorted(seed_ids)),
            "vocabulary": len(vocabulary), "t0_frequent": len(f0), "t1_frequent": len(f1),
            "t0_above_max": int(sum(over_max(int(c), seeds_total) for c in t0_counts)),
            "t1_above_max": int(sum(over_max(int(c), seeds_total) for c in t1_counts)),
            "t1_items_total": int(t1.nnz), "rules": len(left),
            "rules_sha256": array_sha256(left.astype(np.int64), right.astype(np.int64), both),
            "vocabulary_sha256": json_sha256(vocabulary),
            "backward_links": sum(link["later_us"] <= link["seed_us"] for link in links),
            "links": links}, {"vocabulary": vocabulary, "left": left, "right": right, "both": both,
                              "t0_count": t0_counts[left], "t1_count": t1_counts[right]}


def sample_links(links: list[dict]) -> dict:
    by_seed: defaultdict[str, list[dict]] = defaultdict(list)
    for link in links:
        by_seed[link["seed"]].append(link)
    linked = sorted(by_seed)

    def best(seed: str) -> dict:
        return min(by_seed[seed], key=lambda link: (-link["cosine"], link["later_us"], link["later"]))

    if len(linked) >= LINK_SAMPLE:
        drawn = np.random.default_rng(SEED).choice(len(linked), size=LINK_SAMPLE, replace=False)
        return {"linked_seeds": len(linked), "enough": True, "links": [best(linked[int(k)]) for k in drawn]}
    return {"linked_seeds": len(linked), "enough": False, "links": sorted(links, key=lambda l: (l["seed"], l["later"]))}


# --- steps, each in a fresh process ------------------------------------------------------------------

def run_step(inputs: Inputs, output: Path, step: str, repeat: int) -> dict:
    """One step; prepare runs once, the others read prepare's saved files."""
    if step == "prepare":
        rows, groups, topics, hashes = read_inputs(inputs)
        started = time.perf_counter()
        entities, ner = find_entities([story_text(row) for row in rows])
        ner_seconds = time.perf_counter() - started
        baskets = article_baskets(rows, entities, topics)
        stories = {"ids": [row["id"] for row in rows], "groups": groups,
                   "times": [None if (moment := verified_time(row)) is None else moment.isoformat() for row in rows]}
        with private_path(output / "entities.jsonl").open("x", encoding="utf-8") as stream:
            for row, found in zip(rows, entities, strict=True):
                stream.write(json.dumps({"id": row["id"], "entities": found}, ensure_ascii=True) + "\n")
        (output / "entities.jsonl").chmod(0o600)
        save(output / "baskets.json", baskets)
        save(output / "stories.json", stories)
        record = {"step": step, "inputs": hashes, "stories": len(rows), "ner": ner, "ner_seconds": ner_seconds,
                  "entities_sha256": digest(output / "entities.jsonl"), "baskets_sha256": json_sha256(baskets),
                  "stories_sha256": json_sha256(stories), "entity_mentions": sum(map(len, entities)),
                  "peak_memory_bytes": peak_memory(), **{key: STARTUP[key] for key in SAME_IN_EVERY_RUN}}
        save(output / "prepare.json", record)
        return record
    prepared = load(output / "prepare.json")
    if inputs.hashes() != prepared["inputs"]:
        raise ValueError("the inputs changed after prepare")
    baskets = load(output / "baskets.json")
    if json_sha256(baskets) != prepared["baskets_sha256"]:
        raise ValueError("the saved baskets changed after prepare")
    if step in ("subset", "full"):
        chosen = [baskets[k] for k in subset_positions(len(baskets))] if step == "subset" else baskets
        started = time.perf_counter()
        mined = mine_rules(chosen)
        seconds = time.perf_counter() - started
        save(output / f"{step}-{repeat}.rules.json", mined)
        record = {"output_sha256": json_sha256(mined)}
    elif step == "followups":
        stories = load(output / "stories.json")
        if json_sha256(stories) != prepared["stories_sha256"]:
            raise ValueError("the saved story table changed after prepare")
        times = [None if value is None else datetime.fromisoformat(value) for value in stories["times"]]
        tfidf = sparse.load_npz(inputs.files()["tfidf.npz"]).tocsr()
        if tfidf.shape[0] != len(baskets):
            raise ValueError("the TF-IDF rows do not match the stories")
        started = time.perf_counter()
        table = group_table(stories["ids"], stories["groups"], times)
        result, arrays = followups(table, group_names(baskets, stories["groups"]), tfidf)
        seconds = time.perf_counter() - started
        save(output / f"{step}-{repeat}.links.json", result)
        save(output / f"{step}-{repeat}.vocabulary.json", arrays["vocabulary"])
        with private_path(output / f"{step}-{repeat}.rules.npz").open("xb") as stream:
            np.savez(stream, **{key: np.asarray(value) for key, value in arrays.items() if key != "vocabulary"})
        (output / f"{step}-{repeat}.rules.npz").chmod(0o600)
        record = {"output_sha256": json_sha256(result)}
    else:
        raise ValueError(f"unknown step {step!r}")
    record.update({"step": step, "repeat": repeat, "seconds": seconds, "peak_memory_bytes": peak_memory(),
                   **{key: STARTUP[key] for key in SAME_IN_EVERY_RUN}})
    save(output / f"{step}-{repeat}.json", record)
    return record


def run_child(inputs: Inputs, output: Path, step: str, repeat: int) -> None:
    if inputs != REAL:
        raise ValueError("a fresh child process reads the real inputs only")
    completed = subprocess.run(
        [sys.executable, str(HERE), "child", step, "--repeat", str(repeat), "--output", str(output)],
        cwd=ML, env={**os.environ, "NEWS_ENV_FILE": "/nonexistent/x.env"}, capture_output=True, text=True)
    if completed.returncode:
        raise RuntimeError(f"{step} run {repeat} failed:\n{completed.stderr[-4000:]}")


def summarize(output: Path) -> dict:
    prepared = load(output / "prepare.json")
    runs = {step: [load(output / f"{step}-{k}.json") for k in range(1, RUNS + 1)] for step in STEPS[1:]}
    for step, records in runs.items():
        for record in records:
            if any(record[key] != prepared[key] for key in SAME_IN_EVERY_RUN):
                raise ValueError(f"{step} ran with different code, libraries or settings")
        if len({record["output_sha256"] for record in records}) != 1:
            raise ValueError(f"the {RUNS} {step} runs gave different outputs")
    full = load(output / "full-1.rules.json")
    linked = load(output / "followups-1.links.json")
    top, distinct = top_rules(full["rules"])
    sample = sample_links(linked["links"])
    slowest = max(record["seconds"] for record in runs["subset"])
    selection = {"rules": top, "links": sample["links"]}
    bars = {
        "rules_available": {"distinct_pairs": distinct, "needed": TOP_RULES, "met": distinct >= TOP_RULES},
        "mining_time": {"slowest_seconds": slowest, "limit_seconds": TIME_LIMIT_SECONDS,
                        "met": slowest <= TIME_LIMIT_SECONDS},
        "linked_seeds": {"linked": sample["linked_seeds"], "needed": LINK_SAMPLE, "met": sample["enough"]},
        "forward": {"links": len(linked["links"]), "backward": linked["backward_links"],
                    "met": linked["backward_links"] == 0},
        "human": "untested: the 50 rule grades and the link grades are pending",
    }
    summary = {
        "rules": rules_record(), "inputs": prepared["inputs"], "stories": prepared["stories"],
        "ner": {key: prepared[key] for key in ("ner", "ner_seconds", "entity_mentions", "entities_sha256",
                                               "peak_memory_bytes")},
        "baskets_sha256": prepared["baskets_sha256"], "stories_sha256": prepared["stories_sha256"],
        "article_rules": {key: full[key] for key in ("baskets", "distinct_items", "above_max", "frequent_pairs")}
        | {"frequent_items": len(full["frequent_items"]), "rules": len(full["rules"]), "distinct_pairs": distinct},
        "followups": {key: value for key, value in linked.items() if key != "links"}
        | {"links": len(linked["links"]), "linked_seeds": sample["linked_seeds"]},
        "seconds": {step: [record["seconds"] for record in records] for step, records in runs.items()},
        "peak_memory_bytes": {step: [record["peak_memory_bytes"] for record in records]
                              for step, records in runs.items()},
        "output_sha256": {step: records[0]["output_sha256"] for step, records in runs.items()},
        "selection_sha256": json_sha256(selection), "bars": bars,
        "provenance": {key: prepared[key] for key in SAME_IN_EVERY_RUN},
    }
    save(output / "selection.json", selection)
    return summary


def trial(inputs: Inputs, output: Path, *, spawn: Callable[[Inputs, Path, str, int], None] = run_child) -> dict:
    output = output_directory(output)
    output.mkdir(parents=True, mode=0o700)
    spawn(inputs, output, "prepare", 1)
    for step in STEPS[1:]:
        for repeat in range(1, RUNS + 1):
            spawn(inputs, output, step, repeat)
    result = summarize(output)
    save(output / "result.json", result)
    return result


# --- grading sheets ------------------------------------------------------------------------------------

def sheet_cell(value: str) -> str:
    """A spreadsheet reads a cell that starts with = + - @ (after any whitespace), a tab or a return as a formula."""
    if value.lstrip().startswith(FORMULA_STARTS) or value[:1] in ("\t", "\r"):
        return "'" + value
    return value


def spellings(entities: list[list[list[str]]]) -> dict[str, str]:
    """Each cleaned name's most common original spelling (spaces joined); ties go to the alphabetically first."""
    counts: defaultdict[str, Counter[str]] = defaultdict(Counter)
    for found in entities:
        for text, label in found:
            if label in KEEP_LABELS and (name := clean_name(text)) is not None:
                counts[name][" ".join(text.split())] += 1
    return {name: min(found.items(), key=lambda pair: (-pair[1], pair[0]))[0] for name, found in counts.items()}


def describe(item: str, spelling: dict[str, str]) -> tuple[str, bool]:
    kind, _, value = item.partition(":")
    if kind == "topic":
        return value.replace("_", " and "), True
    return spelling.get(value, value), False


def rule_words(rule: dict, spelling: dict[str, str]) -> str:
    left, left_topic = describe(rule["left"], spelling)
    right, right_topic = describe(rule["right"], spelling)
    start = f"Stories about {left}" if left_topic else f"Stories that mention {left}"
    end = f"also tend to be about {right}" if right_topic else f"also tend to mention {right}"
    return f"{start} {end}."


def write_private(path: Path, contents: bytes) -> None:
    with private_path(path).open("xb") as stream:
        stream.write(contents)
    path.chmod(0o600)


def csv_bytes(fields: tuple[str, ...], rows: list[dict]) -> bytes:
    text = io.StringIO(newline="")
    writer = csv.DictWriter(text, fieldnames=fields, lineterminator="\n")
    writer.writeheader()
    writer.writerows(rows)
    return text.getvalue().encode("utf-8")


def make_sheets(source: Path, output: Path, inputs: Inputs) -> dict:
    result = load(source / "result.json")
    selection = load(source / "selection.json")
    if json_sha256(selection) != result["selection_sha256"] or inputs.hashes() != result["inputs"]:
        raise ValueError("the selection or the inputs differ from the saved trial result")
    entities_path = source / "entities.jsonl"
    if digest(entities_path) != result["ner"]["entities_sha256"]:
        raise ValueError("the saved entity names differ from the trial result")
    entities = [json.loads(line)["entities"] for line in entities_path.read_text(encoding="utf-8").splitlines()]
    rows = [json.loads(line) for line in inputs.files()["documents.jsonl"].read_text(encoding="utf-8").splitlines()]
    stories = load(source / "stories.json")
    if json_sha256(stories) != result["stories_sha256"] or [row["id"] for row in rows] != stories["ids"]:
        raise ValueError("the snapshot's stories differ from the trial's story table")
    spelling = spellings(entities)
    output = output_directory(output)
    output.mkdir(parents=True, mode=0o700)

    rule_order = np.random.default_rng(SEED).permutation(len(selection["rules"]))
    rule_rows, rule_key = [], []
    for code, k in enumerate(rule_order, start=1):
        rule = selection["rules"][int(k)]
        rule_code = f"R{code:02d}"
        rule_rows.append({"rule_code": rule_code, "rule": sheet_cell(rule_words(rule, spelling)), "grade": "", "note": ""})
        rule_key.append({"rule_code": rule_code, "rank": int(k) + 1, **rule,
                         "score": str(score(rule)), "support_x_lift": float(score(rule))})

    def shown(position: int) -> dict:
        row = rows[position]
        return {"headline": str(row.get("title") or "").strip(), "publisher": str(row.get("publisher") or "").strip(),
                "published_at": str(row.get("published_at") or "").strip(),
                "display": str(row.get("display_text") or "").strip()}

    link_order = np.random.default_rng(SEED).permutation(len(selection["links"]))
    link_rows, link_key, shown_ids, shown_groups = [], [], set(), set()
    for code, k in enumerate(link_order, start=1):
        link = selection["links"][int(k)]
        link_code = f"L{code:02d}"
        first, later = shown(link["seed_story"]), shown(link["later_story"])
        link_rows.append({"link_code": link_code,
                          **{f"{field}_first": sheet_cell(first[field]) for field in STORY_FIELDS},
                          **{f"{field}_later": sheet_cell(later[field]) for field in STORY_FIELDS},
                          "grade": "", "note": ""})
        story_ids = [stories["ids"][link["seed_story"]], stories["ids"][link["later_story"]]]
        link_key.append({"link_code": link_code, "draw": int(k) + 1, **link, "story_ids": story_ids})
        shown_ids.update(story_ids)
        shown_groups.update((link["seed"], link["later"]))

    files = {
        "rule-sheet.csv": csv_bytes(RULE_FIELDS, rule_rows),
        "link-sheet.csv": csv_bytes(LINK_FIELDS, link_rows),
        "grading-guide.txt": (
            "POC.6 grading. Keep each rule_code and link_code unchanged. Give every row a grade, and use note for "
            "a short reason. A blank counts against the bars: it is not a 2, and one blank rule means the F bar "
            "cannot pass. You can fill blanks before scoring. A leading ' on a cell is not part of the text; it only "
            "stops a spreadsheet from reading the text as a formula.\n"
            "rule-sheet.csv: grade each rule 2 (sensible and useful), 1 (true but obvious), F (a name fragment, "
            "or the same thing named twice, such as 'rahul' and 'gandhi' or 'us' and 'united states') or "
            "0 (wrong or meaningless). The rules are in random order, with no numbers.\n"
            "link-sheet.csv: each row shows a first story and a later story. Grade 2 (the later story is a "
            "genuine later development of the first), 1 (the same news again, or only related) or 0 (unrelated).\n"
            f"Planned grading session: {GRADE_DATE}.\n").encode(),
        "rule-key.json": (json.dumps(rule_key, ensure_ascii=False, sort_keys=True, indent=2) + "\n").encode(),
        "link-key.json": (json.dumps(link_key, ensure_ascii=False, sort_keys=True, indent=2) + "\n").encode(),
        "shown-story-ids.json": (json.dumps({"stories": sorted(shown_ids), "groups": sorted(shown_groups)},
                                            ensure_ascii=False, indent=2) + "\n").encode(),
    }
    for name, contents in files.items():
        write_private(output / name, contents)
    manifest = {"grade_date": GRADE_DATE, "source_result_sha256": digest(source / "result.json"),
                "selection_sha256": result["selection_sha256"], "inputs": result["inputs"],
                "rules": len(rule_rows), "links": len(link_rows), "shown_stories": len(shown_ids),
                "shown_groups": len(shown_groups), "commit": STARTUP["commit"],
                "files": {name: hashlib.sha256(contents).hexdigest() for name, contents in files.items()}}
    save(output / "manifest.json", manifest)
    return manifest


# --- command line ------------------------------------------------------------------------------------

def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("command", choices=("trial", "child", "sheets"))
    parser.add_argument("step", nargs="?", choices=STEPS)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--source", type=Path)
    parser.add_argument("--repeat", type=int, default=1)
    args = parser.parse_args()
    require_no_env_file()
    require_development_seed()
    require_extras()
    ensure_clean()
    with offline(), threadpool_limits(limits=THREADS):
        if args.command == "child":
            if args.step is None:
                raise SystemExit("child needs a step")
            run_step(REAL, private_path(args.output), args.step, args.repeat)
        elif args.command == "trial":
            result = trial(REAL, args.output)
            print(json.dumps({"bars": result["bars"], "output_sha256": result["output_sha256"]}, indent=2))
        else:
            if args.source is None:
                raise SystemExit("sheets needs --source")
            manifest = make_sheets(source_path(args.source), args.output, REAL)
            print(json.dumps({key: manifest[key] for key in ("rules", "links", "shown_stories")}, indent=2))


if __name__ == "__main__":
    main()
