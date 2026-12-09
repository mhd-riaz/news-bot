"""POC.4 Stage A: several interests, saved vectors, training labels, no people or database.

From ml/, use NEWS_ENV_FILE=/nonexistent/x.env and uv run --no-sync python
poc/poc4_profiles.py freeze|tune|check --output artifacts/poc/poc-4/<commit>/<phase>.
Tune and check also need --source pointing at the frozen cases.
Documents contain publisher text; Index parses it in memory. No text is printed or saved here.
"""

from __future__ import annotations

import argparse
import contextlib
import json
import os
import resource
import socket
import sys
import time
from collections import Counter, defaultdict
from datetime import UTC, datetime
from pathlib import Path
from unittest.mock import patch

import numpy as np
from scipy.cluster.hierarchy import fcluster, linkage
from scipy.spatial.distance import pdist
from sklearn.metrics import adjusted_rand_score
from sklearn.preprocessing import normalize
from threadpoolctl import threadpool_info, threadpool_limits

sys.path.insert(0, str(Path(__file__).resolve().parent))
import harness  # noqa: E402
from poc3_clusters import machine_details  # noqa: E402
from newsrec.data import digest, read_json  # noqa: E402
from newsrec.index import Index, METHODS  # noqa: E402

HERE = Path(__file__).resolve()
ML = HERE.parents[1]
OUTPUT_ROOT = ML / "artifacts/poc/poc-4"
SNAPSHOT = ML / "artifacts/recommender/demo-20261124T084052Z"
DOCUMENT_HASH = "d4cb8ffc7404cce6b07fe725776ab8cee1deeda1960694a766247a58110e36b2"
LABEL_HASH = "c4759756007c2a647bad4d6e60adfe475d5af75b729dfafbd8ebb0631e793860"
SEED, THREADS, DRAWS, PER_HALF, LIMIT = 20261207, 2, 10_000, 250, 5
FIXED_NOW = datetime(2026, 11, 24, 8, 40, 52, tzinfo=UTC)
CUTS = tuple(value / 100 for value in range(10, 151, 5))
TYPES = {"1x3": (1, 3), "1x6": (1, 6), "2x3": (2, 3),
         "3x1": (3, 1), "3x3": (3, 3), "3x6": (3, 6)}
EXPECTED = (1401, 1402, 336)
LIBRARIES = (*harness.LIBRARIES, "threadpoolctl")
CODE = ("poc/poc4_profiles.py", "poc/harness.py", "poc/poc3_clusters.py",
        "poc/poc4_verify.py", "src/newsrec/index.py", "src/newsrec/data.py")
COLUMNS = ("one_group", "ari", *(f"{method}_{name}" for method in METHODS for name in
            ("hits_today", "hits_new", "hits_delta", "coverage_today", "coverage_new", "coverage_delta")))
STARTUP = {**harness.provenance(*LIBRARIES), **machine_details(),
           "code_sha256": {name: digest(ML / name) for name in CODE},
           "uv_lock_sha256": digest(ML / "uv.lock"), "seed": SEED, "threads": THREADS}
LIMITS = [
    "AI-made topic labels measure agreement, not human usefulness. On 7 Dec topic agreement "
    "put TF-IDF last while people and the separate AI pass put it first.",
    "One saved snapshot and SVD fit. Liked-story groups are disjoint between halves, but "
    "topics and the eligible result pool are shared. Intervals are conditional on that pool.",
    "Likes only: the dislike penalty is not tested. No fresh snapshot, V4 topics or grader.",
    "Gate A only decides whether grading is worth doing. No production adoption is approved.",
]


def rules() -> dict:
    return {"seed": SEED, "threads": THREADS, "draws": DRAWS, "per_half": PER_HALF,
            "fixed_now": FIXED_NOW.isoformat(), "window": "",
            "limit": LIMIT, "cuts": list(CUTS), "types": {key: list(v) for key, v in TYPES.items()},
            "selection": "fixed_checks_then_worst_coverage_gain_then_largest_cut",
            "split": "balanced_disjoint_liked_groups_shared_candidate_pool",
            "bootstrap": "mean_liked_group_multiplicity_within_type"}


def require_no_env_file() -> None:
    value = os.environ.get("NEWS_ENV_FILE")
    if value != "/nonexistent/x.env" or Path(value).exists():
        raise RuntimeError("set NEWS_ENV_FILE=/nonexistent/x.env")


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
        raise RuntimeError("POC.4 is offline; network and database connections are forbidden")

    with (patch.object(socket.socket, "connect", refuse),
          patch.object(socket.socket, "connect_ex", refuse),
          patch.object(socket, "create_connection", refuse)):
        yield


def private_path(path: Path) -> Path:
    path, root = path.resolve(), OUTPUT_ROOT.resolve()
    commit = STARTUP["commit"]
    if (not commit or not path.is_relative_to(root) or path == root
            or path.relative_to(root).parts[0] != commit[:7]):
        raise ValueError("output must be inside ml/artifacts/poc/poc-4/<current commit>/")
    return path


def output_directory(path: Path) -> Path:
    path = private_path(path)
    if path.exists():
        raise FileExistsError(path)
    return path


def save(path: Path, value: object) -> None:
    path = private_path(path)
    with path.open("x", encoding="utf-8") as stream:
        json.dump(value, stream, sort_keys=True, ensure_ascii=True, allow_nan=False)
        stream.write("\n")


def read_lines(path: Path) -> list[dict]:
    with path.open(encoding="utf-8") as stream:
        return [json.loads(line) for line in stream if line.strip()]


def training_topics(rows: list[dict]) -> dict[str, str]:
    topics = {}
    for row in rows:
        if row["split"] != "train":
            continue
        for value in harness.identities(row):
            if value in topics:
                raise ValueError("training label identities overlap")
            topics[value] = row["topic"]
    return topics


def training_pool(index: Index, rows: list[dict]) -> tuple[list[dict], dict]:
    topics = training_topics(rows)
    protected = {value for row in rows if row["split"] == "test" for value in harness.identities(row)}
    if protected & topics.keys():
        raise ValueError("training identities overlap protected identities")
    protected_groups = {index.groups[index.positions[value]] for value in protected if value in index.positions}
    counts = Counter({"unmatched_training_records": 0, "spare_alias_ids": 0, "protected_groups": 0,
                      "no_tfidf_features": 0, "zero_svd": 0, "zero_neural": 0})
    pool = []
    for row in rows:
        if row["split"] != "train":
            continue
        matches = sorted((index.positions[value] for value in harness.identities(row) if value in index.positions))
        if not matches:
            counts["unmatched_training_records"] += 1
            continue
        counts["spare_alias_ids"] += len(matches) - 1
        position = index.positions.get(row["article_id"], matches[0])
        group = index.groups[position]
        if group in protected_groups:
            counts["protected_groups"] += 1
            continue
        if not index.has_features[position]:
            counts["no_tfidf_features"] += 1
            continue
        if not np.linalg.norm(index.matrices["svd"][position]):
            counts["zero_svd"] += 1
            continue
        if not np.linalg.norm(index.matrices["neural"][position]):
            counts["zero_neural"] += 1
            continue
        article_id = index.rows[position]["id"]
        pool.append({"id": article_id, "position": position, "group": group,
                     "publisher": index.rows[position]["publisher"], "topic": topics[article_id]})
    pool.sort(key=lambda row: row["position"])
    if len({row["id"] for row in pool}) != len(pool):
        raise ValueError("an article was included more than once")
    return pool, dict(counts)


def input_hashes(snapshot: Path, labels: Path) -> dict:
    names = {"manifest.json", "training.json", "documents.jsonl", "groups.json", "topics.json",
             "assignments.npy", "tfidf.npz", "svd.npy", "neural.npy"}
    names.update(read_json(snapshot / "training.json")["artifacts"])
    if any(Path(name).name != name for name in names):
        raise ValueError("snapshot artifact names must not contain paths")
    return {"snapshot": {name: digest(snapshot / name) for name in sorted(names)},
            "labels_sha256": digest(labels)}


def load_inputs(snapshot: Path, labels: Path, expected: tuple[int, int, int] = EXPECTED):
    index = Index(snapshot, clock=lambda: FIXED_NOW)
    inventory = harness.label_inventory(snapshot, labels)
    inventory.pop("training_ids")
    observed = tuple(inventory[key] for key in
                     ("matched_train_records", "matched_train_ids", "protected_test_ids"))
    if observed != expected:
        raise ValueError("label inventory does not match the pre-run counts")
    pool, exclusions = training_pool(index, harness.read_labels(labels))
    if not pool:
        raise ValueError("there are no eligible training stories")
    details = {"inventory": inventory, "exclusions": exclusions, "eligible": len(pool),
               "snapshot_articles": len(index.rows),
               "snapshot_featureless": int((~index.has_features).sum()),
               "widths": {name: int(matrix.shape[1]) for name, matrix in index.matrices.items()}}
    return index, pool, details, input_hashes(snapshot, labels)


def split_groups(pool: list[dict], rng: np.random.Generator) -> tuple[list[list[dict]], dict]:
    by_group = defaultdict(list)
    topics = sorted({row["topic"] for row in pool})
    for row in pool:
        by_group[row["group"]].append(row)
    groups = sorted(by_group)
    rng.shuffle(groups)
    groups.sort(key=lambda group: -len(by_group[group]))
    counts = np.zeros((2, len(topics)), dtype=np.int64)
    halves: list[list[dict]] = [[], []]
    for group in groups:
        addition = np.array([sum(row["topic"] == topic for row in by_group[group]) for topic in topics])
        difference = counts[0] - counts[1]
        costs = [int(np.square(difference + addition).sum()), int(np.square(difference - addition).sum())]
        side = int(rng.integers(2)) if costs[0] == costs[1] else int(costs[1] < costs[0])
        counts[side] += addition
        halves[side].extend(by_group[group])
    for half in halves:
        half.sort(key=lambda row: row["position"])
    return halves, {"stories": [len(half) for half in halves],
                    "groups": [len({row["group"] for row in half}) for half in halves]}


def sample_cases(pool: list[dict]) -> tuple[list[list[dict]], dict]:
    rng = np.random.default_rng(SEED)
    halves, details = split_groups(pool, rng)
    by_topic = [defaultdict(list), defaultdict(list)]
    for side, half in enumerate(halves):
        for row in half:
            by_topic[side][row["topic"]].append(row)
    cases: list[list[dict]] = [[], []]
    details["types"] = {}
    details["half_ids"] = [[row["id"] for row in half] for half in halves]
    details["audit"] = []
    for name, (topic_count, stories) in TYPES.items():
        eligible = sorted(topic for topic in by_topic[0] if all(
            len({row["group"] for row in by_topic[side][topic]}) >= stories for side in range(2)))
        if len(eligible) < topic_count:
            raise ValueError(f"too few training topics for profile type {name}")
        attempts, repeated_group, duplicate_profile = 0, 0, 0
        for side in range(2):
            seen = set()
            while len(seen) < PER_HALF:
                attempts += 1
                if attempts > PER_HALF * 2 * 10_000:
                    raise ValueError(f"not enough distinct profiles for type {name}")
                chosen_topics = rng.choice(eligible, topic_count, replace=False)
                chosen = [by_topic[side][topic][int(i)] for topic in chosen_topics for i in
                          rng.choice(len(by_topic[side][topic]), stories, replace=False)]
                if len({row["group"] for row in chosen}) != len(chosen):
                    repeated_group += 1
                    details["audit"].append({"type": name, "side": side, "outcome": "repeated_group"})
                    continue
                chosen.sort(key=lambda row: row["position"])
                key = tuple(row["id"] for row in chosen)
                if key in seen:
                    duplicate_profile += 1
                    details["audit"].append({"type": name, "side": side, "outcome": "duplicate_profile"})
                    continue
                seen.add(key)
                cases[side].append({"type": name, "liked": list(key)})
                details["audit"].append({"type": name, "side": side, "outcome": "accepted"})
        details["types"][name] = {"eligible_topics": len(eligible), "attempts": attempts,
                                  "repeated_group": repeated_group, "duplicate_profile": duplicate_profile}
    return cases, details


class PoolRanker:
    def __init__(self, index: Index, positions: list[int]):
        self.index = index
        self.positions = np.asarray(positions, dtype=np.int64)
        if len(set(positions)) != len(positions) or positions != sorted(positions):
            raise ValueError("pool positions must be unique and in snapshot order")
        self.matrices = {name: matrix[self.positions] for name, matrix in index.matrices.items()}

    def ordered(self, liked: tuple[int, ...], method: str) -> list[tuple[int, float]]:
        matrix = self.index.matrices[method]
        usable = [i for i in liked if self.index.has_features[i]]
        if not usable:
            raise ValueError("these articles have no usable features")
        profile = np.asarray(matrix[usable].mean(axis=0)).reshape(1, -1)
        if not np.linalg.norm(profile):
            raise ValueError("these articles have no usable features")
        scores = np.asarray(self.matrices[method] @ normalize(profile)[0]).ravel()
        ranking = np.argsort(-scores, kind="stable")
        return [(int(self.positions[i]), float(scores[i])) for i in ranking
                if self.index.has_features[self.positions[i]] and scores[i] > 0]

    def select(self, streams: list[list[tuple[int, float]]], liked: tuple[int, ...],
               limit: int = LIMIT) -> list[list]:
        blocked = {self.index.groups[i] for i in liked}
        chosen_groups: set[str] = set()
        publishers: Counter[str] = Counter()
        chosen = []
        for cap in (max(2, limit // 3), limit):
            cursors = [0] * len(streams)
            while len(chosen) < limit:
                progress = False
                for stream_no, stream in enumerate(streams):
                    while cursors[stream_no] < len(stream):
                        position, score = stream[cursors[stream_no]]
                        cursors[stream_no] += 1
                        group = self.index.groups[position]
                        publisher = self.index.rows[position]["publisher"]
                        if group in blocked or group in chosen_groups or publishers[publisher] >= cap:
                            continue
                        chosen.append([self.index.rows[position]["id"], round(score, 5)])
                        chosen_groups.add(group)
                        publishers[publisher] += 1
                        progress = True
                        break
                    if len(chosen) == limit:
                        break
                if not progress:
                    break
            if len(chosen) == limit:
                break
        return chosen

    def today(self, liked: tuple[int, ...], method: str) -> list[list]:
        return self.select([self.ordered(liked, method)], liked)


def cluster_tree(vectors: np.ndarray) -> np.ndarray:
    if vectors.ndim != 2 or not np.isfinite(vectors).all() or np.any(np.linalg.norm(vectors, axis=1) == 0):
        raise ValueError("clustering needs finite, nonzero saved SVD vectors")
    if len(vectors) < 2:
        return np.empty((0, 4))
    distances = np.clip(pdist(vectors, metric="cosine"), 0.0, 2.0)
    return linkage(distances, method="average")


def clusters(tree: np.ndarray, count: int, cut: float) -> np.ndarray:
    if count == 1:
        return np.ones(1, dtype=np.int64)
    return fcluster(tree, t=cut, criterion="distance")


def ordered_groups(liked: tuple[int, ...], labels: np.ndarray) -> list[tuple[int, ...]]:
    groups = [tuple(i for i, label in zip(liked, labels, strict=True) if label == group)
              for group in sorted(set(labels))]
    return sorted(groups, key=lambda group: (-len(group), min(group)))


def metrics(case: dict, predicted: list[int], today: dict, new: dict, pool_by_id: dict) -> np.ndarray:
    truth = [pool_by_id[value]["topic"] for value in case["liked"]]
    wanted = set(truth)
    result = [float(len(set(predicted)) == 1), float(adjusted_rand_score(truth, predicted))]
    for method in METHODS:
        values = []
        for lists in (today, new):
            found = [pool_by_id[item[0]]["topic"] for item in lists[method]]
            if len(found) > LIMIT:
                raise ValueError("a result exceeds the fixed limit")
            values.append((sum(topic in wanted for topic in found) / LIMIT, len(set(found) & wanted) / len(wanted)))
        result.extend((values[0][0], values[1][0], values[1][0] - values[0][0],
                       values[0][1], values[1][1], values[1][1] - values[0][1]))
    return np.asarray(result, dtype=np.float64)


def observations(index: Index, pool: list[dict], cases: list[dict], cuts: tuple[float, ...], output: Path):
    by_id = {row["id"]: row for row in pool}
    ranker = PoolRanker(index, [row["position"] for row in pool])
    full = PoolRanker(index, list(range(len(index.rows))))
    values = np.empty((len(cuts), len(cases), len(COLUMNS)), dtype=np.float64)
    equalities = {"whole_snapshot": 0, "one_group": 0}
    with private_path(output).open("x", encoding="utf-8") as stream:
        for number, case in enumerate(cases):
            liked = tuple(by_id[value]["position"] for value in case["liked"])
            tree = cluster_tree(np.asarray(index.matrices["svd"][list(liked)]))
            today = {method: ranker.today(liked, method) for method in METHODS}
            for method in METHODS:
                expected = [[item["id"], item["score"]] for item in index.recommend(
                    {"liked": case["liked"], "method": method, "limit": LIMIT})["items"]]
                if full.today(liked, method) != expected:
                    raise RuntimeError("whole-snapshot mean path differs from Index.recommend")
                equalities["whole_snapshot"] += 1
            saved = {"case": number, "today": today, "cuts": {}}
            cache: dict[tuple[str, tuple[int, ...]], list[tuple[int, float]]] = {}
            for cut_no, cut in enumerate(cuts):
                labels = clusters(tree, len(liked), cut)
                groups = ordered_groups(liked, labels)
                new = {}
                for method in METHODS:
                    streams = []
                    for group in groups:
                        key = (method, group)
                        if key not in cache:
                            cache[key] = ranker.ordered(group, method)
                        streams.append(cache[key])
                    new[method] = ranker.select(streams, liked)
                    if len(groups) == 1:
                        if new[method] != today[method]:
                            raise RuntimeError("one-group path differs from today's mean path")
                        equalities["one_group"] += 1
                values[cut_no, number] = metrics(case, labels.tolist(), today, new, by_id)
                saved["cuts"][str(cut)] = {"labels": labels.tolist(), "new": new}
            stream.write(json.dumps(saved, separators=(",", ":"), allow_nan=False) + "\n")
    return values, equalities


def summaries(values: np.ndarray, cases: list[dict], pool: list[dict], *, intervals: bool) -> dict:
    by_id = {row["id"]: row for row in pool}
    group_lists = [[by_id[value]["group"] for value in case["liked"]] for case in cases]
    groups = sorted({group for group_list in group_lists for group in group_list})
    where = {group: i for i, group in enumerate(groups)}
    draws = None
    if intervals:
        draws = np.random.default_rng(SEED).multinomial(
            len(groups), np.full(len(groups), 1 / len(groups)), size=DRAWS)
    result = {}
    for name in TYPES:
        selected = [i for i, case in enumerate(cases) if case["type"] == name]
        if len(selected) != PER_HALF:
            raise ValueError("the profile-type count differs from the frozen rule")
        data = values[selected]
        mean = data.mean(axis=0)
        bounds = None
        if draws is not None:
            contribution = np.zeros((len(groups), len(COLUMNS) + 1), dtype=np.float64)
            for i in selected:
                for group in group_lists[i]:
                    contribution[where[group], 0] += 1 / len(group_lists[i])
                    contribution[where[group], 1:] += values[i] / len(group_lists[i])
            totals = draws @ contribution
            if np.any(totals[:, 0] == 0):
                raise ValueError("a bootstrap draw gave a profile type zero weight")
            bounds = np.quantile(totals[:, 1:] / totals[:, :1], [0.025, 0.975], axis=0)
        result[name] = {"profiles": len(selected), **{
            key: {"value": float(mean[j]), "interval": None if bounds is None else bounds[:, j].tolist()}
            for j, key in enumerate(COLUMNS)}}
    return result


def gate(summary: dict) -> dict:
    fixed, gains = [], []
    for name, (topics, _) in TYPES.items():
        if name not in summary:
            raise ValueError("all profile types are required")
        def add(key: str, bar: float):
            entry = summary[name][key]
            passed = entry["value"] >= bar or abs(entry["value"] - bar) <= 1e-12
            fixed.append({"type": name, "metric": key, "bar": bar, **entry, "met": bool(passed)})

        add("one_group", 0.95) if topics == 1 else add("ari", 0.60)
        for method in METHODS:
            add(f"{method}_hits_delta", -0.02 if topics == 1 else (-0.05 if method == "tfidf" else -0.03))
            if topics == 3:
                key = f"{method}_coverage_delta"
                add(key, 0.15)
                entry = summary[name][key]
                gains.append({"type": name, "method": method, "interval": entry["interval"],
                              "met": entry["interval"] is not None and entry["interval"][0] > 0})
    return {"fixed": fixed, "paired_gains": gains, "fixed_met": sum(row["met"] for row in fixed),
            "met": len(fixed) == 33 and all(row["met"] for row in fixed) and all(row["met"] for row in gains)}


def choose_cut(candidates: dict) -> float:
    def objective(item):
        cut, summary = item
        worst = min(summary[name][f"{method}_coverage_delta"]["value"]
                    for name, (topics, _) in TYPES.items() if topics == 3 for method in METHODS)
        return gate(summary)["fixed_met"], worst, float(cut)
    return float(max(candidates.items(), key=objective)[0])


def finish_record(started: float) -> dict:
    peak = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
    return {"elapsed_seconds": time.perf_counter() - started,
            "peak_memory_bytes": int(peak if sys.platform == "darwin" else peak * 1024),
            "thread_pools": [{key: entry[key] for key in ("internal_api", "num_threads")}
                             for entry in threadpool_info()]}


def freeze(snapshot: Path, labels: Path, output: Path) -> dict:
    require_no_env_file()
    ensure_clean()
    output = output_directory(output)
    started = time.perf_counter()
    index, pool, details, inputs = load_inputs(snapshot, labels)
    cases, sampling = sample_cases(pool)
    output.mkdir(parents=True)
    save(output / "pool.json", pool)
    save(output / "split.json", sampling.pop("half_ids"))
    save(output / "sampling.json", sampling.pop("audit"))
    for half, records in zip(("tune", "check"), cases, strict=True):
        save(output / f"{half}.json", records)
    record = {"startup": STARTUP, "rules": rules(), "snapshot": str(snapshot.resolve()),
              "labels": str(labels.resolve()), "details": details, "sampling": sampling,
              "inputs": inputs, "files": {name: digest(output / name) for name in
                                        ("pool.json", "split.json", "sampling.json", "tune.json", "check.json")}}
    ensure_clean()
    if input_hashes(snapshot, labels) != inputs:
        raise RuntimeError("inputs changed during freezing")
    record.update(finish_record(started))
    save(output / "freeze.json", record)
    return record


def load_frozen(source: Path):
    require_no_env_file()
    ensure_clean()
    source = private_path(source)
    frozen = read_json(source / "freeze.json")
    if frozen["startup"] != STARTUP or frozen["rules"] != rules():
        raise ValueError("startup code, environment or rules differ from the freeze")
    for name, expected in frozen["files"].items():
        if digest(source / name) != expected:
            raise ValueError("frozen case-list or pool hash differs")
    snapshot, labels = Path(frozen["snapshot"]), Path(frozen["labels"])
    index, pool, details, inputs = load_inputs(snapshot, labels)
    if inputs != frozen["inputs"] or details != frozen["details"] or pool != read_json(source / "pool.json"):
        raise ValueError("frozen inputs or eligible pool differ")
    halves = [read_json(source / f"{half}.json") for half in ("tune", "check")]
    by_id = {row["id"]: row for row in pool}
    used = []
    for cases in halves:
        seen = set()
        groups = set()
        if Counter(case["type"] for case in cases) != {name: PER_HALF for name in TYPES}:
            raise ValueError("frozen case types or counts differ")
        for case in cases:
            topics, count = TYPES[case["type"]]
            rows = [by_id[value] for value in case["liked"]]
            key = (case["type"], tuple(case["liked"]))
            if (len(rows) != topics * count or len({row["group"] for row in rows}) != len(rows)
                    or sorted(Counter(row["topic"] for row in rows).values()) != [count] * topics
                    or key in seen or [row["position"] for row in rows] != sorted(row["position"] for row in rows)):
                raise ValueError("a frozen profile violates its sampling rule")
            seen.add(key)
            groups.update(row["group"] for row in rows)
        used.append(groups)
    if used[0] & used[1]:
        raise ValueError("liked story groups overlap between halves")
    return frozen, index, pool, halves


def chosen_cut(source: Path, frozen: dict) -> dict:
    path = source / "chosen-cut.json"
    if not path.is_file():
        raise ValueError("check requires the saved chosen cut")
    choice = read_json(path)
    result_path = private_path(Path(choice["tune_result"]))
    if (choice["freeze_sha256"] != digest(source / "freeze.json")
            or choice["cases"] != frozen["files"]
            or digest(result_path) != choice["tune_result_sha256"]):
        raise ValueError("saved cut provenance differs")
    result = read_json(result_path)
    if choice["cut"] != result["chosen_cut"] or choice["cut"] != choose_cut(result["candidates"]):
        raise ValueError("saved cut is not the fixed tuning choice")
    return choice


def run_phase(phase: str, source: Path, output: Path) -> dict:
    if phase not in ("tune", "check"):
        raise ValueError("phase must be tune or check")
    output = output_directory(output)
    frozen, index, pool, halves = load_frozen(source)
    source = private_path(source)
    if phase == "tune" and any((source / name).exists() for name in
                                ("chosen-cut.json", "check.started.json", "tune.started.json")):
        raise FileExistsError("these frozen cases have already entered tuning or checking")
    choice = chosen_cut(source, frozen) if phase == "check" else None
    cut_hash = digest(source / "chosen-cut.json") if choice is not None else None
    save(source / f"{phase}.started.json",
         {"output": str(output), "freeze_sha256": digest(source / "freeze.json"), "cut_sha256": cut_hash})
    output.mkdir(parents=True)
    started = time.perf_counter()
    cases = halves[0 if phase == "tune" else 1]
    cuts = CUTS if choice is None else (choice["cut"],)
    values, equalities = observations(index, pool, cases, cuts, output / "observations.jsonl")
    candidates = {str(cut): summaries(values[i], cases, pool, intervals=False) for i, cut in enumerate(cuts)}
    cut = choose_cut(candidates) if choice is None else choice["cut"]
    summary = summaries(values[cuts.index(cut)], cases, pool, intervals=True)
    result = {"phase": phase, "chosen_cut": cut, "candidates": candidates, "summary": summary,
              "gate": gate(summary), "equalities": equalities, "startup": STARTUP, "rules": rules(),
              "freeze_sha256": digest(source / "freeze.json"), "cases": frozen["files"],
              "observations_sha256": digest(output / "observations.jsonl"), "limits": LIMITS}
    ensure_clean()
    if input_hashes(Path(frozen["snapshot"]), Path(frozen["labels"])) != frozen["inputs"]:
        raise RuntimeError("inputs changed during the phase")
    if any(digest(source / name) != expected for name, expected in frozen["files"].items()):
        raise RuntimeError("case hashes changed during the phase")
    if choice is not None and digest(source / "chosen-cut.json") != cut_hash:
        raise RuntimeError("the chosen cut changed during checking")
    result.update(finish_record(started))
    save(output / "result.json", result)
    if phase == "tune":
        save(source / "chosen-cut.json", {"cut": cut, "tune_result": str(output / "result.json"),
             "tune_result_sha256": digest(output / "result.json"), "cases": frozen["files"],
             "freeze_sha256": digest(source / "freeze.json")})
    return result


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawTextHelpFormatter)
    parser.add_argument("command", choices=("freeze", "tune", "check"))
    parser.add_argument("--source", type=Path)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    require_no_env_file()
    if args.command != "freeze" and args.source is None:
        parser.error("tune and check require --source")
    with offline(), threadpool_limits(limits=THREADS):
        if args.command == "freeze":
            if digest(SNAPSHOT / "documents.jsonl") != DOCUMENT_HASH or digest(harness.LABELS) != LABEL_HASH:
                raise ValueError("the fixed Stage A snapshot or labels differ")
            result = freeze(SNAPSHOT, harness.LABELS, args.output)
            print(json.dumps({"eligible": result["details"]["eligible"], "case_hashes": result["files"]}))
        else:
            result = run_phase(args.command, args.source, args.output)
            print(json.dumps({"phase": args.command, "cut": result["chosen_cut"],
                              "fixed_checks_met": result["gate"]["fixed_met"], "gate_met": result["gate"]["met"]}))


if __name__ == "__main__":
    main()
