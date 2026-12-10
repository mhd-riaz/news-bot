"""POC.6 independent check. It never imports poc6_rules and recomputes everything its own way.

From ml/, with NEWS_ENV_FILE=/nonexistent/x.env:
  uv run --no-sync python poc/poc6_verify.py artifacts/poc/poc-6/<commit>/trial \
      --sheets artifacts/poc/poc-6/<commit>/sheets --output artifacts/poc/poc-6/<commit>/verification.json
It reads the saved trial and sheet files, the snapshot and POC.0's V4 topics. Names are cleaned again from the
saved spaCy output; baskets, pair counts (plain counting and bitsets), rules, the top 50, follow-up rules,
cosines, links, the sample, the offline bars and the sheets are all rebuilt here. It prints counts only.
"""

from __future__ import annotations

import argparse
import csv
import functools
import hashlib
import io
import itertools
import json
import os
import subprocess
import sys
import unicodedata
from collections import Counter, defaultdict
from collections.abc import Iterator
from datetime import date, datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

import numpy as np
from scipy import sparse

ML = Path(__file__).resolve().parents[1]
SNAPSHOT = ML / "artifacts/recommender/poc-20261207T171019Z"
TOPICS = ML / "artifacts/poc/poc-0/362afea/topics/topics.json"
PINNED = {
    "documents.jsonl": "8a32304d5d9b7d404468aff717168643be4afb0af0821314beb8498649e6efe1",
    "groups.json": "94494e52d343ebb883fa8e4d764e0a0efcffeb57b89f5607604487bce0500899",
    "tfidf.npz": "5c3db6490ef985b8945b093ec67fb79204935a83ebda6fe2e0f79c498023a968",
    "topics.json": "eee3cb5cc15ddb47e4404dce9ee1896b434c8e45b69a46158e5015275fe7314c",
}
KEEP = {"PERSON", "NORP", "FAC", "ORG", "GPE", "LOC", "PRODUCT", "EVENT", "WORK_OF_ART", "LAW"}
SEED, RUNS, TOP, SAMPLE, SUBSET, LIMIT = 20261207, 3, 50, 30, 30_000, 60.0
FIRST_SEED_DAY, SEED_DAY_COUNT, WINDOW = date(2026, 11, 24), 6, 7
INDIA = ZoneInfo("Asia/Kolkata")


def sha_file(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def sha_json(value: object) -> str:
    return hashlib.sha256(json.dumps(value, sort_keys=True, ensure_ascii=True, allow_nan=False).encode()).hexdigest()


def read(path: Path) -> object:
    return json.loads(path.read_text(encoding="utf-8"))


def kept(count: int, total: int) -> bool:
    """Not above 20% of baskets, and at least 0.002 of them; exact integers."""
    return 5 * count <= total and 500 * count >= total


# --- names, rebuilt from the rule text --------------------------------------------------------------------

def is_word(ch: str) -> bool:
    return ch.isalnum() or ch == "_"


def clean(text: str) -> str | None:
    s = unicodedata.normalize("NFKC", text).casefold().replace("\u2019", "'").strip()
    if s.endswith("'s"):
        s = s[:-2]
    if s.startswith("the") and len(s) > 3 and s[3].isspace():
        s = s[3:].lstrip()
    s = " ".join(s.replace(".", "").split())
    start, end = 0, len(s)
    while start < end and not is_word(s[start]):
        start += 1
    while end > start and not is_word(s[end - 1]):
        end -= 1
    s = s[start:end]
    return s if len(s) >= 2 and any(ch.isalnum() and not ch.isdecimal() for ch in s) else None


def names_of(found: list[list[str]], own: set[str]) -> set[str]:
    pairs = [(clean(text), label) for text, label in found if label in KEEP]
    pairs = [(name, label) for name, label in pairs if name]
    full = sorted({name for name, label in pairs if label == "PERSON" and len(name.split(" ")) > 1})
    out = set()
    for name, label in pairs:
        if label == "PERSON" and len(name.split(" ")) == 1:
            hits = [person for person in full if person.split(" ")[-1] == name]
            name = hits[0] if len(hits) == 1 else name
        if name not in own:
            out.add(name)
    return out


def rebuild_baskets(rows: list[dict], entities: list[list[list[str]]], topics: dict[str, str]) -> list[list[str]]:
    baskets = []
    for row, found in zip(rows, entities, strict=True):
        own = {name for name in (clean(row.get("publisher") or ""), clean(row.get("source_name") or "")) if name}
        items = ["ent:" + name for name in names_of(found, own)]
        if topics[row["id"]] != "unsorted":
            items.append("topic:" + topics[row["id"]])
        baskets.append(sorted(set(items)))
    return baskets


# --- article rules by plain counting --------------------------------------------------------------------

def count_rules(baskets: list[list[str]]) -> dict:
    total = len(baskets)
    single = Counter(item for basket in baskets for item in basket)
    frequent = {item: c for item, c in single.items() if kept(c, total)}
    pairs = Counter(pair for basket in baskets
                    for pair in itertools.combinations(sorted(i for i in basket if i in frequent), 2))
    pairs = {pair: c for pair, c in pairs.items() if 500 * c >= total}
    rules = []
    for (a, b), c in pairs.items():
        if c * total > frequent[a] * frequent[b]:
            rules += [{"left": a, "right": b, "both": c, "left_count": frequent[a], "right_count": frequent[b]},
                      {"left": b, "right": a, "both": c, "left_count": frequent[b], "right_count": frequent[a]}]
    rules.sort(key=lambda r: (r["left"], r["right"]))
    return {"baskets": total, "distinct_items": len(single),
            "above_max": sorted(i for i, c in single.items() if 5 * c > total),
            "frequent_items": dict(sorted(frequent.items())), "frequent_pairs": len(pairs), "rules": rules}


def compare_rank(x: dict, y: dict) -> int:
    left = x["both"] ** 2 * y["left_count"] * y["right_count"]
    right = y["both"] ** 2 * x["left_count"] * x["right_count"]
    if left != right:
        return -1 if left > right else 1
    if x["both"] != y["both"]:
        return -1 if x["both"] > y["both"] else 1
    return -1 if (x["left"], x["right"]) < (y["left"], y["right"]) else 1


def best_fifty(rules: list[dict]) -> tuple[list[dict], int]:
    pick: dict[frozenset, dict] = {}
    for rule in rules:
        key = frozenset((rule["left"], rule["right"]))
        if key not in pick:
            pick[key] = rule
            continue
        held = pick[key]
        if rule["left_count"] < held["left_count"] or (
                rule["left_count"] == held["left_count"] and rule["left"] < held["left"]):
            pick[key] = rule
    ordered = sorted(pick.values(), key=functools.cmp_to_key(compare_rank))
    return ordered[:TOP], len(ordered)


# --- follow-ups with sets and bitsets ----------------------------------------------------------------------

def recount_followups(stories: dict, baskets: list[list[str]], tfidf: sparse.csr_matrix) -> dict:
    first: dict[str, tuple[datetime, str, int]] = {}
    for k, (story, group, value) in enumerate(zip(stories["ids"], stories["groups"], stories["times"], strict=True)):
        if value is None:
            continue
        moment = datetime.fromisoformat(value)
        if group not in first or (moment, story) < first[group][:2]:
            first[group] = (moment, story, k)
    day = {group: info[0].astimezone(INDIA).date() for group, info in first.items()}
    names: defaultdict[str, set[str]] = defaultdict(set)
    for basket, group in zip(baskets, stories["groups"], strict=True):
        names[group] |= {item[4:] for item in basket if item.startswith("ent:")}
    seed_days = [FIRST_SEED_DAY + timedelta(days=k) for k in range(SEED_DAY_COUNT)]
    seeds = sorted(group for group in first if day[group] in seed_days)
    on_day: defaultdict[date, list[str]] = defaultdict(list)
    for group in sorted(first):
        on_day[day[group]].append(group)
    window = {d: [g for k in range(1, WINDOW + 1) for g in on_day.get(d + timedelta(days=k), [])] for d in seed_days}

    def later_names() -> Iterator[tuple[int, str, set[str]]]:
        """(seed position, seed, t1 names) for every seed, day by day; rebuilt on each pass to save memory."""
        for d in seed_days:
            holders: defaultdict[str, list[str]] = defaultdict(list)
            for g in window[d]:
                for name in names[g]:
                    holders[name].append(g)
            for s in (s for s in seeds if day[s] == d):
                sharing = {g for name in names[s] for g in holders.get(name, ())}
                yield position[s], s, set().union(*(names[g] for g in sharing)) if sharing else set()

    position = {s: k for k, s in enumerate(seeds)}
    total = len(seeds)
    c0 = Counter(n for s in seeds for n in names[s])
    c1: Counter[str] = Counter()
    for _, _, t1 in later_names():
        c1.update(t1)
    f0 = sorted(n for n, c in c0.items() if kept(c, total))
    f1 = sorted(n for n, c in c1.items() if kept(c, total))
    row0, row1 = {n: k for k, n in enumerate(f0)}, {n: k for k, n in enumerate(f1)}
    flags0 = np.zeros((len(f0), total), dtype=bool)
    flags1 = np.zeros((len(f1), total), dtype=bool)
    for s in seeds:
        flags0[[row0[n] for n in names[s] if n in row0], position[s]] = True
    for k, _, t1 in later_names():
        flags1[[row1[n] for n in t1 if n in row1], k] = True

    def bitsets(flags: np.ndarray, wanted: list[str]) -> dict[str, int]:
        return {n: int.from_bytes(np.packbits(flags[k], bitorder="little").tobytes(), "little")
                for k, n in enumerate(wanted)}

    bits0, bits1 = bitsets(flags0, f0), bitsets(flags1, f1)
    del flags0, flags1
    rules = []
    for a in f0:
        for b in f1:
            both = (bits0[a] & bits1[b]).bit_count()
            if 500 * both >= total and both * total > c0[a] * c1[b]:
                rules.append((a, b, both))
    allowed = defaultdict(set)
    for a, b, _ in rules:
        allowed[a].add(b)
    links, nearest_to_cut = [], 1.0
    for d in seed_days:
        others = window[d]
        if not others:
            continue
        block = tfidf[[first[g][2] for g in others]]
        for s in (s for s in seeds if day[s] == d):
            values = (block @ tfidf[first[s][2]].T).toarray().ravel().astype(np.float64)
            nearest_to_cut = min(nearest_to_cut, float(np.min(np.abs(values - 0.60))))
            for index in np.flatnonzero(values >= 0.60):
                g = others[int(index)]
                matched = sorted([a, b] for a in names[s] for b in names[g] if b in allowed.get(a, ()))
                if matched:
                    links.append({"seed": s, "later": g, "cosine": float(values[index]), "rules": matched,
                                  "forward": first[g][0] > first[s][0], "later_first": first[g][0]})
    links.sort(key=lambda link: (link["seed"], link["later"]))
    return {"groups_with_day": len(first), "seeds": total, "seed_ids_sha256": sha_json(seeds),
            "t0_frequent": len(f0), "t1_frequent": len(f1), "rules": sorted(rules), "links": links,
            "nearest_cosine_to_cut": nearest_to_cut,
            "first_story": {group: info[2] for group, info in first.items()}}


def own_time(row: dict) -> str | None:
    """The rule's verified date, parsed here: date_verified true and a time with a time zone."""
    value = row.get("published_at")
    if row.get("date_verified") is not True or not isinstance(value, str):
        return None
    try:
        moment = datetime.fromisoformat(value)
    except ValueError:
        return None
    return None if moment.tzinfo is None or moment.utcoffset() is None else moment.isoformat()


def redraw(links: list[dict]) -> list[tuple[str, str]]:
    by_seed: defaultdict[str, list[dict]] = defaultdict(list)
    for link in links:
        by_seed[link["seed"]].append(link)
    seeds = sorted(by_seed)
    if len(seeds) < SAMPLE:
        return [(link["seed"], link["later"]) for link in sorted(links, key=lambda l: (l["seed"], l["later"]))]
    chosen = []
    for k in np.random.default_rng(SEED).choice(len(seeds), size=SAMPLE, replace=False):
        options = sorted(by_seed[seeds[int(k)]], key=lambda l: (-l["cosine"], l["later_first"], l["later"]))
        chosen.append((options[0]["seed"], options[0]["later"]))
    return chosen


# --- sheets ---------------------------------------------------------------------------------------------

def escaped(value: str) -> str:
    """The rule-text escape: a leading ' when a spreadsheet would read the cell as a formula."""
    risky = value.lstrip()[:1] in ("=", "+", "-", "@") or value[:1] in ("\t", "\r")
    return "'" + value if risky else value


def check_sheets(folder: Path, trial: Path, rows: list[dict], entities: list[list[list[str]]],
                 selection: dict, first_story: dict[str, int]) -> dict:
    manifest = read(folder / "manifest.json")
    problems = [name for name, value in manifest["files"].items() if sha_file(folder / name) != value]
    problems += [path.name for path in folder.iterdir() if path.stat().st_mode & 0o077]
    if manifest["source_result_sha256"] != sha_file(trial / "result.json"):
        problems.append("source result")
    counts: defaultdict[str, Counter] = defaultdict(Counter)
    for found in entities:
        for text, label in found:
            if label in KEEP and (name := clean(text)):
                counts[name][" ".join(text.split())] += 1
    spelling = {name: sorted(c.items(), key=lambda kv: (-kv[1], kv[0]))[0][0] for name, c in counts.items()}

    def words(item: str) -> tuple[str, bool]:
        kind, value = item.split(":", 1)
        return (value.replace("_", " and "), True) if kind == "topic" else (spelling.get(value, value), False)

    rule_rows = list(csv.DictReader(io.StringIO((folder / "rule-sheet.csv").read_text(encoding="utf-8"))))
    rule_key = {entry["rule_code"]: entry for entry in read(folder / "rule-key.json")}
    rule_codes = [row["rule_code"] for row in rule_rows]
    if (len(rule_rows) != len(selection["rules"]) or len(set(rule_codes)) != len(rule_codes)
            or sorted(rule_codes) != sorted(rule_key)):
        problems.append("rule sheet rows differ from the selection")
    keyed = sorted((entry["left"], entry["right"]) for entry in rule_key.values())
    if keyed != sorted((r["left"], r["right"]) for r in selection["rules"]):
        problems.append("rule key differs from the selection")
    for row in rule_rows:
        entry = rule_key[row["rule_code"]]
        left, left_topic = words(entry["left"])
        right, right_topic = words(entry["right"])
        text = (f"Stories about {left}" if left_topic else f"Stories that mention {left}") + " " + (
            f"also tend to be about {right}." if right_topic else f"also tend to mention {right}.")
        if list(row) != ["rule_code", "rule", "grade", "note"] or row["rule"] != escaped(text) or row["grade"]:
            problems.append(f"rule row {row['rule_code']}")
    link_rows = list(csv.DictReader(io.StringIO((folder / "link-sheet.csv").read_text(encoding="utf-8"))))
    link_key = {entry["link_code"]: entry for entry in read(folder / "link-key.json")}
    link_codes = [row["link_code"] for row in link_rows]
    if (len(link_rows) != len(selection["links"]) or len(set(link_codes)) != len(link_codes)
            or sorted(link_codes) != sorted(link_key)):
        problems.append("link sheet rows differ from the selection")
    by_id = {row["id"]: row for row in rows}
    shown = set()
    for row in link_rows:
        entry = link_key[row["link_code"]]
        own = [rows[first_story[entry["seed"]]]["id"], rows[first_story[entry["later"]]]["id"]]
        if entry["story_ids"] != own:
            problems.append(f"link row {row['link_code']} shows other stories than each group's first story")
        for side, story in zip(("first", "later"), entry["story_ids"], strict=True):
            doc = by_id[story]
            expected = {"headline": doc.get("title") or "", "publisher": doc.get("publisher") or "",
                        "published_at": doc.get("published_at") or "", "display": doc.get("display_text") or ""}
            for field, value in expected.items():
                if row[f"{field}_{side}"] != escaped(str(value).strip()):
                    problems.append(f"link row {row['link_code']} {field}_{side}")
            shown.add(story)
    pairs = sorted((entry["seed"], entry["later"]) for entry in link_key.values())
    if pairs != sorted((link["seed"], link["later"]) for link in selection["links"]):
        problems.append("link key differs from the selection")
    listed = read(folder / "shown-story-ids.json")
    if listed["stories"] != sorted(shown) or listed["groups"] != sorted({g for pair in pairs for g in pair}):
        problems.append("shown-story list")
    return {"rules": len(rule_rows), "links": len(link_rows), "shown_stories": len(shown), "problems": problems}


# --- the whole check -------------------------------------------------------------------------------------

def recalculate(trial: Path, sheets: Path | None = None, *, snapshot: Path = SNAPSHOT, topics_path: Path = TOPICS,
                pinned: dict[str, str] | None = PINNED) -> dict:
    files = {"documents.jsonl": snapshot / "documents.jsonl", "groups.json": snapshot / "groups.json",
             "tfidf.npz": snapshot / "tfidf.npz", "topics.json": topics_path}
    hashes = {name: sha_file(path) for name, path in files.items()}
    result, selection = read(trial / "result.json"), read(trial / "selection.json")
    checks: dict[str, bool] = {
        "inputs_pinned": pinned is None or hashes == pinned,
        "inputs_match_result": hashes == result["inputs"],
        "selection_hash": sha_json(selection) == result["selection_sha256"],
    }
    rows = [json.loads(line) for line in files["documents.jsonl"].read_text(encoding="utf-8").splitlines()]
    topics = {entry["id"]: entry["topic"] for entry in read(files["topics.json"])}
    lines = (trial / "entities.jsonl").read_text(encoding="utf-8").splitlines()
    entities = [json.loads(line)["entities"] for line in lines]
    checks["entities_hash"] = sha_file(trial / "entities.jsonl") == result["ner"]["entities_sha256"]
    checks["entities_line_up"] = [json.loads(line)["id"] for line in lines] == [row["id"] for row in rows]
    baskets = rebuild_baskets(rows, entities, topics)
    saved_baskets = read(trial / "baskets.json")
    checks["baskets_rebuilt"] = baskets == saved_baskets and sha_json(baskets) == result["baskets_sha256"]

    full = count_rules(baskets)
    checks["full_rules"] = full == read(trial / "full-1.rules.json")
    positions = sorted(int(k) for k in np.random.default_rng(SEED).choice(len(baskets), size=min(SUBSET, len(baskets)),
                                                                          replace=False))
    subset = count_rules([baskets[k] for k in positions])
    checks["subset_rules"] = subset == read(trial / "subset-1.rules.json")
    records = {step: [read(trial / f"{step}-{k}.json") for k in range(1, RUNS + 1)]
               for step in ("subset", "full", "followups")}
    checks["runs_identical"] = all(len({r["output_sha256"] for r in rs}) == 1 for rs in records.values())
    checks["saved_outputs_hash"] = (sha_json(full) == records["full"][0]["output_sha256"]
                                    and sha_json(subset) == records["subset"][0]["output_sha256"])
    top, distinct = best_fifty(full["rules"])
    checks["top_fifty"] = top == selection["rules"]

    stories = read(trial / "stories.json")
    checks["stories_line_up"] = (stories["ids"] == [row["id"] for row in rows]
                                 and stories["groups"] == read(files["groups.json"])
                                 and stories["times"] == [own_time(row) for row in rows])
    tfidf = sparse.load_npz(files["tfidf.npz"]).tocsr()
    follow = recount_followups(stories, baskets, tfidf)
    saved = read(trial / "followups-1.links.json")
    vocabulary = read(trial / "followups-1.vocabulary.json")
    arrays = np.load(trial / "followups-1.rules.npz")
    saved_rules = sorted((vocabulary[int(a)], vocabulary[int(b)], int(c))
                         for a, b, c in zip(arrays["left"], arrays["right"], arrays["both"], strict=True))
    checks["followup_rules"] = saved_rules == follow["rules"] and len(saved_rules) == saved["rules"]
    checks["followup_counts"] = all(saved[key] == follow[key] for key in
                                    ("groups_with_day", "seeds", "seed_ids_sha256", "t0_frequent", "t1_frequent"))
    mine = [(l["seed"], l["later"], l["rules"]) for l in follow["links"]]
    theirs = [(l["seed"], l["later"], l["rules"]) for l in saved["links"]]
    checks["links"] = mine == theirs
    checks["link_cosines"] = len(mine) == len(theirs) and all(
        a["cosine"] == b["cosine"] for a, b in zip(follow["links"], saved["links"], strict=True))
    checks["all_forward"] = all(link["forward"] for link in follow["links"]) and saved["backward_links"] == 0
    first_story = follow["first_story"]
    checks["first_stories"] = all(
        link["seed_story"] == first_story[link["seed"]] and link["later_story"] == first_story[link["later"]]
        for link in (*saved["links"], *selection["links"]))
    drawn = redraw(follow["links"])
    checks["sample"] = drawn == [(link["seed"], link["later"]) for link in selection["links"]]
    linked = len({link["seed"] for link in follow["links"]})
    slowest = max(r["seconds"] for r in records["subset"])
    bars = {"rules_available": distinct >= TOP, "mining_time": slowest <= LIMIT, "linked_seeds": linked >= SAMPLE,
            "forward": checks["all_forward"]}
    checks["bars"] = all(result["bars"][name]["met"] == value for name, value in bars.items())
    report = {
        "checks": checks,
        "numbers": {
            "stories": len(rows), "entity_mentions": sum(map(len, entities)),
            "distinct_items": full["distinct_items"], "above_max": full["above_max"],
            "frequent_items": len(full["frequent_items"]), "frequent_pairs": full["frequent_pairs"],
            "rules": len(full["rules"]), "distinct_pairs": distinct,
            "subset": {"baskets": subset["baskets"], "frequent_items": len(subset["frequent_items"]),
                       "rules": len(subset["rules"])},
            "followups": {key: follow[key] for key in ("groups_with_day", "seeds", "t0_frequent", "t1_frequent")}
            | {"rules": len(follow["rules"]), "links": len(follow["links"]), "linked_seeds": linked,
               "nearest_cosine_to_cut": follow["nearest_cosine_to_cut"]},
            "slowest_subset_seconds": slowest, "bars": bars,
        },
    }
    if sheets is not None:
        sheet_report = check_sheets(sheets, trial, rows, entities, selection, first_story)
        checks["sheets"] = not sheet_report["problems"]
        report["sheets"] = sheet_report
    report["verified"] = all(checks.values())
    report["provenance"] = {"commit": git("rev-parse", "HEAD"), "clean_tree": git("status", "--porcelain") == "",
                            "checker_sha256": sha_file(Path(__file__).resolve())}
    return report


def git(*args: str) -> str | None:
    try:
        return subprocess.run(["git", *args], cwd=ML, capture_output=True, text=True, check=True,
                              timeout=60).stdout.strip()
    except (OSError, subprocess.SubprocessError):
        return None


def private_output(path: Path) -> Path:
    """The report names items, so it may only go to ml/artifacts/poc/poc-6/<current commit>/."""
    root, commit = (ML / "artifacts/poc/poc-6").resolve(), git("rev-parse", "HEAD")
    path = path.resolve()
    if not commit or not path.is_relative_to(root) or path.relative_to(root).parts[0] != commit[:7]:
        raise SystemExit("--output must be inside ml/artifacts/poc/poc-6/<current commit>/")
    return path


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("trial", type=Path)
    parser.add_argument("--sheets", type=Path)
    parser.add_argument("--output", type=Path)
    args = parser.parse_args()
    if os.environ.get("NEWS_ENV_FILE") != "/nonexistent/x.env":
        raise SystemExit("set NEWS_ENV_FILE=/nonexistent/x.env")
    report = recalculate(args.trial, args.sheets)
    if args.output is not None:
        output = private_output(args.output)
        output.parent.mkdir(parents=True, exist_ok=True)
        with output.open("x", encoding="utf-8") as stream:
            json.dump(report, stream, sort_keys=True, indent=2)
            stream.write("\n")
        output.chmod(0o600)
    json.dump({"verified": report["verified"], "checks": report["checks"]}, sys.stdout, indent=2)
    print()
    if not report["verified"]:
        raise SystemExit(1)


if __name__ == "__main__":
    main()
