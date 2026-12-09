"""Independently recalculate POC.5 Trial A numbers and hashes. Never imports the trial module.

Use NEWS_ENV_FILE=/nonexistent/x.env uv run --no-sync python poc/poc5_verify.py <trial-folder> --output <file>.
Only counts, numbers, booleans and SHA-256 values are printed; no article text and no story IDs.
It rebuilds the grouping vectors, the candidate pairs, today's grouping and each DBSCAN rule from the
saved snapshot with its own code, and it checks the saved average-linkage groups against the rule's
own properties (every pair allowed, mean distance inside a group at most 1 - cut, no two groups that
could still merge). It then recalculates every metric, ratio, range, hash and the selection.
"""

from __future__ import annotations

import hashlib
import json
import math
import os
import re
import statistics
import subprocess
from collections import Counter
from datetime import UTC, datetime, timedelta
from pathlib import Path

import numpy as np
from scipy import sparse
from sklearn.feature_extraction.text import TfidfVectorizer

ML = Path(__file__).resolve().parents[1]
WINDOW_US = 48 * 3600 * 1_000_000
GUARD_US = 20 * 3600 * 1_000_000
CUTS = (0.7, 0.6, 0.5)
ARMS = [f"{kind}-{cut:.1f}" for kind in ("linkage", "dbscan") for cut in CUTS]
ORDER = [f"{kind}-{cut:.1f}" for cut in sorted(CUTS) for kind in ("linkage", "dbscan")]
MAX_GROUP, MIN_SAMPLES = 30, 3
EPOCH = datetime(1970, 1, 1, tzinfo=UTC)
FIELDS = ("id", "title", "publisher", "published_at", "date_verified", "normalized_url", "content_hash")
BASE_COMMIT = "a687574675d31bb9255348bc36f250e6d2a99c62"
MEASURED_CODE = ("ml/poc/poc5_events.py", "ml/poc/harness.py", "ml/poc/poc3_clusters.py", "ml/src/newsrec/model.py",
                 "ml/src/newsmlv2/dedup.py", "ml/src/newsrec/data.py", "ml/uv.lock")
REVIEWED_CODE = ("ml/poc/poc5_verify.py", "ml/poc/poc5_development.py", "ml/poc/poc5_frozen.py",
                 "ml/tests/newsmlv2/test_poc_events.py")  # the test file must stay last: its tests are counted
CHECK_FILES = ("mutations.json", "rehearsal.json", "stress.json", "ml-test.log")


def sha(path: Path) -> str:
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def read(path: Path):
    return json.loads(path.read_text(encoding="utf-8"))


def array_sha(*arrays: np.ndarray) -> str:
    result = hashlib.sha256()
    for array in arrays:
        little = np.ascontiguousarray(array).astype(array.dtype.newbyteorder("<"), copy=False)
        result.update(f"{little.dtype.str}:{little.shape}".encode())
        result.update(little.tobytes())
    return result.hexdigest()


def matrix_sha(matrix: sparse.csr_matrix) -> str:
    copy = matrix.tocsr(copy=True)
    copy.sort_indices()
    return array_sha(np.array(copy.shape, dtype="<i8"), copy.indptr.astype("<i8"), copy.indices.astype("<i8"),
                     copy.data.astype("<f4"))


def pairs_sha(i, j, sim) -> str:
    return array_sha(i.astype("<i4"), j.astype("<i4"), sim.astype("<f4"))


def list_sha(groups: list[str]) -> str:
    return hashlib.sha256(json.dumps(groups).encode()).hexdigest()


def micros(value) -> int | None:
    if not isinstance(value, str):
        return None
    try:
        moment = datetime.fromisoformat(value)
    except ValueError:
        return None
    return None if moment.utcoffset() is None else (moment - EPOCH) // timedelta(microseconds=1)


def load_snapshot(snapshot: Path) -> tuple[list[dict], list[str]]:
    manifest = read(snapshot / "manifest.json")
    path = snapshot / "documents.jsonl"
    if sha(path) != manifest["documents_sha256"]:
        raise AssertionError("the snapshot digest differs from its manifest")
    rows, texts = [], []
    with path.open(encoding="utf-8") as stream:
        for line in stream:
            row = json.loads(line)
            rows.append({key: row.get(key) for key in FIELDS})
            texts.append(row["text"])
    if len(rows) != manifest["articles"] or len({row["id"] for row in rows}) != len(rows):
        raise AssertionError("the snapshot count or its IDs differ from the manifest")
    return rows, texts


def stories_from(rows: list[dict], matrix: sparse.csr_matrix) -> dict:
    n = len(rows)
    has_features = np.asarray(matrix.getnnz(axis=1) > 0)
    times = np.zeros(n, dtype=np.int64)
    ok = np.zeros(n, dtype=bool)
    for i, row in enumerate(rows):
        stamp = micros(row["published_at"]) if row["date_verified"] is True else None
        if stamp is not None:
            times[i], ok[i] = stamp, True
    codes: dict = {}
    publisher = np.array([codes.setdefault(row["publisher"], len(codes)) for row in rows], dtype=np.int64)
    return {"n": n, "ids": [row["id"] for row in rows], "publisher": publisher, "times": times, "ok": ok,
            "features": has_features, "eligible": has_features & ok, "publishers": len(codes)}


def forbidden(stories: dict, left: np.ndarray, right: np.ndarray) -> np.ndarray:
    gap = np.abs(stories["times"][left] - stories["times"][right])
    return (gap > WINDOW_US) | ((stories["publisher"][left] == stories["publisher"][right]) & (gap > GUARD_US))


def production_dt(value):
    try:
        return datetime.fromisoformat(value) if value else None
    except ValueError:
        return None


def template_pair(rows, parsed, i, j) -> bool:
    if rows[i]["publisher"] != rows[j]["publisher"] or parsed[i] is None or parsed[j] is None:
        return False
    return abs(parsed[i] - parsed[j]) > timedelta(hours=20)


def independent_scan(rows: list[dict], matrix: sparse.csr_matrix, stories: dict, *, batch: int = 128) -> dict:
    """Candidate pairs, today's pairs at its cut, and every stage count, with a different batch size."""
    n = stories["n"]
    x_t = matrix.T.tocsr()
    parsed = [production_dt(row["published_at"]) for row in rows]
    counts = Counter()
    keep = []
    near_pairs = []
    for start in range(0, n, batch):
        block = (matrix[start:start + batch] @ x_t).tocoo()
        left, right, score = block.row.astype(np.int64) + start, block.col.astype(np.int64), block.data
        upper = right > left
        left, right, score = left[upper], right[upper], score[upper]
        near = ~(score < np.float32(0.90))
        near_pairs.append((left[near], right[near]))
        wide = score.astype(np.float64) >= 0.5
        left, right, score = left[wide], right[wide], score[wide]
        counts["raw_pairs"] += len(left)
        usable = stories["eligible"][left] & stories["eligible"][right]
        counts["dropped_ineligible"] += int((~usable).sum())
        left, right, score = left[usable], right[usable], score[usable]
        gap = np.abs(stories["times"][left] - stories["times"][right])
        inside = gap <= WINDOW_US
        counts["dropped_outside_window"] += int((~inside).sum())
        left, right, score, gap = left[inside], right[inside], score[inside], gap[inside]
        guard = (stories["publisher"][left] == stories["publisher"][right]) & (gap > GUARD_US)
        counts["dropped_by_guard"] += int(guard.sum())
        left, right, score = left[~guard], right[~guard], score[~guard]
        order = np.lexsort((right, left))
        keep.append((left[order], right[order], score[order]))
        counts["candidate_pairs"] += len(left)
    i, j, sim = (np.concatenate([part[k] for part in keep]) for k in range(3))
    near_i = np.concatenate([part[0] for part in near_pairs])
    near_j = np.concatenate([part[1] for part in near_pairs])
    funnel = Counter(pairs_at_or_above_cut=len(near_i))
    passing = []
    for a, b in zip(near_i.tolist(), near_j.tolist(), strict=True):
        if template_pair(rows, parsed, a, b):
            funnel["blocked_by_guard"] += 1
            continue
        title_a, title_b = set(rows[a]["title"].lower().split()), set(rows[b]["title"].lower().split())
        if len(title_a & title_b) >= min(4, len(title_a), len(title_b)):
            funnel["passing"] += 1
            passing.append((a, b))
        else:
            funnel["blocked_by_title_words"] += 1
    return {"i": i.astype(np.int32), "j": j.astype(np.int32), "sim": sim.astype(np.float32), "counts": dict(counts),
            "funnel": {key: funnel.get(key, 0) for key in
                       ("pairs_at_or_above_cut", "blocked_by_guard", "blocked_by_title_words", "passing")},
            "passing": passing}


def todays_groups(rows: list[dict], passing: list[tuple[int, int]]) -> list[str]:
    parent = list(range(len(rows)))

    def find(index: int) -> int:
        while parent[index] != index:
            parent[index] = parent[parent[index]]
            index = parent[index]
        return index

    def union(a: int, b: int) -> None:
        a, b = find(a), find(b)
        parent[max(a, b)] = min(a, b)

    seen: dict = {}
    for i, row in enumerate(rows):
        for name in ("normalized_url", "content_hash"):
            value = row.get(name)
            if not value:
                continue
            key = (name, value)
            if key in seen:
                union(i, seen[key])
            seen[key] = i
    for a, b in passing:
        union(a, b)
    return [rows[find(i)]["id"] for i in range(len(rows))]


def rep_of(ids: list[str], groups: list[str]) -> np.ndarray:
    where = {story: i for i, story in enumerate(ids)}
    labels = np.array([where[group] for group in groups], dtype=np.int64)
    _, first, inverse = np.unique(labels, return_index=True, return_inverse=True)
    return first[inverse.reshape(-1)]


def reference_dbscan(n: int, ei, ej, sim, cut: float) -> np.ndarray:
    keep = sim.astype(np.float64) >= cut
    near = [{i} for i in range(n)]
    for a, b in zip(ei[keep].tolist(), ej[keep].tolist(), strict=True):
        near[a].add(b)
        near[b].add(a)
    core = [len(near[i]) >= MIN_SAMPLES for i in range(n)]
    label = [-1] * n
    clusters = 0
    for start in range(n):
        if label[start] != -1 or not core[start]:
            continue
        label[start] = clusters
        stack = [start]
        while stack:
            at = stack.pop()
            for other in near[at]:
                if label[other] == -1:
                    label[other] = clusters
                    if core[other]:
                        stack.append(other)
        clusters += 1
    labels = np.array([n + i if label[i] == -1 else label[i] for i in range(n)], dtype=np.int64)
    _, first, inverse = np.unique(labels, return_index=True, return_inverse=True)
    return first[inverse.reshape(-1)]


def metrics_of(rep: np.ndarray, stories: dict) -> dict:
    n = stories["n"]
    sizes = np.bincount(rep, minlength=n)
    members: dict = {}
    for story, group in enumerate(rep.tolist()):
        members.setdefault(group, set()).add(int(stories["publisher"][story]))
    grouped = sizes[sizes >= 2]
    edges = ((2, 2), (3, 3), (4, 4), (5, 5), (6, 10), (11, 30), (31, 10**9))
    names = ("2", "3", "4", "5", "6-10", "11-30", "31+")
    return {"groups": int((sizes > 0).sum()), "grouped_stories": int(grouped.sum()),
            "largest_group": int(sizes.max()),
            "groups_with_3_publishers": sum(1 for group, publishers in members.items()
                                            if sizes[group] >= 3 and len(publishers) >= 3),
            "size_table": {name: int(((grouped >= low) & (grouped <= high)).sum())
                           for name, (low, high) in zip(names, edges, strict=True)}}


def forbidden_counts(rep: np.ndarray, stories: dict) -> dict:
    by_group: dict = {}
    for story, group in enumerate(rep.tolist()):
        by_group.setdefault(group, []).append(story)
    groups = pairs = judged = unjudged = 0
    for members in by_group.values():
        if len(members) < 2:
            continue
        usable = np.array([m for m in members if stories["eligible"][m]], dtype=np.int64)
        total, checked = len(members) * (len(members) - 1) // 2, len(usable) * (len(usable) - 1) // 2
        unjudged, judged = unjudged + total - checked, judged + checked
        a, b = np.triu_indices(len(usable), k=1)
        found = int(forbidden(stories, usable[a], usable[b]).sum()) if checked else 0
        pairs += found
        groups += found > 0
    return {"groups_with_forbidden_pair": groups, "forbidden_pairs": pairs, "pairs_judged": judged,
            "pairs_with_excluded_story": unjudged}


def kept_counts(today: np.ndarray, rep: np.ndarray) -> dict:
    members: dict = {}
    for story, group in enumerate(today.tolist()):
        members.setdefault(group, []).append(story)
    sizes = Counter(rep.tolist())
    pairs = kept = grouped = still = whole = 0
    groups = 0
    for story_ids in members.values():
        if len(story_ids) < 2:
            continue
        groups += 1
        pairs += len(story_ids) * (len(story_ids) - 1) // 2
        cells = Counter(int(rep[s]) for s in story_ids)
        kept += sum(c * (c - 1) // 2 for c in cells.values())
        grouped += len(story_ids)
        still += sum(1 for s in story_ids if sizes[int(rep[s])] >= 2)
        whole += len(cells) == 1
    return {"today_pairs": pairs, "pairs_kept_together": kept, "today_grouped_stories": grouped,
            "stories_still_grouped": still, "today_groups": groups, "groups_kept_whole": whole}


def lost_reasons(today: np.ndarray, rep: np.ndarray, stories: dict) -> dict:
    """Why a rule did not keep a pair that today's rule groups: excluded story, more than 48 h, guard, or other."""
    members: dict = {}
    for story, group in enumerate(today.tolist()):
        members.setdefault(group, []).append(story)
    totals = Counter()
    for story_ids in members.values():
        if len(story_ids) < 2:
            continue
        ids = np.array(story_ids)
        a, b = np.triu_indices(len(ids), k=1)
        left, right = ids[a], ids[b]
        apart = rep[left] != rep[right]
        left, right = left[apart], right[apart]
        excluded = ~(stories["eligible"][left] & stories["eligible"][right])
        gap = np.abs(stories["times"][left] - stories["times"][right])
        outside = ~excluded & (gap > WINDOW_US)
        guard = ~excluded & ~outside & (stories["publisher"][left] == stories["publisher"][right]) & (gap > GUARD_US)
        totals["excluded_story"] += int(excluded.sum())
        totals["more_than_48_h_apart"] += int(outside.sum())
        totals["blocked_by_guard"] += int(guard.sum())
        totals["allowed_but_kept_apart"] += int((~excluded & ~outside & ~guard).sum())
    reasons = {key: totals.get(key, 0) for key in ("excluded_story", "more_than_48_h_apart", "blocked_by_guard",
                                                   "allowed_but_kept_apart")}
    return {**reasons, "total": sum(reasons.values())}


def linkage_properties(rep: np.ndarray, cut: float, matrix: sparse.csr_matrix, stories: dict, scan: dict,
                       *, tolerance: float = 1e-6) -> dict:
    """A saved average-linkage result must obey the rule's own properties; none needs the trial's code."""
    n = stories["n"]
    distance_cut = 1.0 - cut
    keep = scan["sim"].astype(np.float64) >= cut
    ei, ej = scan["i"][keep], scan["j"][keep]
    parent = list(range(n))

    def find(index: int) -> int:
        while parent[index] != index:
            parent[index] = parent[parent[index]]
            index = parent[index]
        return index

    for a, b in zip(ei.tolist(), ej.tolist(), strict=True):
        parent[find(a)] = find(b)
    in_one_piece = True
    members: dict = {}
    for story, group in enumerate(rep.tolist()):
        members.setdefault(group, []).append(story)
    inside = outside = pair_count = 0
    worst = -math.inf
    for group, story_ids in members.items():
        root = find(story_ids[0])
        if any(find(s) != root for s in story_ids):
            in_one_piece = False
        if len(story_ids) < 2:
            continue
        ids = np.array(story_ids)
        grams = (matrix[ids] @ matrix[ids].T).toarray().astype(np.float64)
        left, right = np.triu_indices(len(ids), k=1)
        if not stories["eligible"][ids].all() or forbidden(stories, ids[left], ids[right]).any():
            outside += 1
        mean = float(np.maximum(0.0, 1.0 - grams[left, right]).mean())
        worst = max(worst, mean)
        inside += mean > distance_cut + tolerance
        pair_count += len(left)
    group_of = rep
    first, second = group_of[ei], group_of[ej]
    apart = first != second
    adjacent = {tuple(sorted(pair)) for pair in zip(first[apart].tolist(), second[apart].tolist(), strict=True)}
    mergeable = 0
    for g, h in adjacent:
        a, b = np.array(members[g]), np.array(members[h])
        cross = (matrix[a] @ matrix[b].T).toarray().astype(np.float64)
        rows_, cols_ = np.meshgrid(a, b, indexing="ij")
        if not forbidden(stories, rows_.ravel(), cols_.ravel()).any():
            mergeable += float(np.maximum(0.0, 1.0 - cross).mean()) <= distance_cut - tolerance
    return {"groups_inside_one_piece": bool(in_one_piece), "groups_with_a_forbidden_pair": int(outside),
            "groups_above_the_distance_cut": int(inside), "worst_mean_distance": None if worst == -math.inf else worst,
            "adjacent_group_pairs_checked": len(adjacent), "mergeable_group_pairs": int(mergeable),
            "pairs_inside_groups": int(pair_count)}


def spread(values) -> dict:
    return {"median": statistics.median(values), "min": min(values), "max": max(values), "runs": list(values)}


def same(left, right) -> bool:
    if isinstance(left, float) or isinstance(right, float):
        return left is not None and right is not None and math.isclose(left, right, rel_tol=1e-12, abs_tol=1e-12)
    return left == right


def expect(name: str, got, want) -> None:
    if isinstance(want, dict) and isinstance(got, dict):
        if set(got) != set(want):
            raise AssertionError(f"{name}: different fields")
        for key in want:
            expect(f"{name}.{key}", got[key], want[key])
    elif isinstance(want, list) and isinstance(got, list):
        if len(got) != len(want):
            raise AssertionError(f"{name}: different lengths")
        for n, (a, b) in enumerate(zip(got, want, strict=True)):
            expect(f"{name}[{n}]", a, b)
    elif not same(got, want):
        raise AssertionError(f"{name}: recalculated value differs from the saved one")


def recalculate(root: Path, snapshot: Path, *, pinned: str | None = None, linkage_checks: bool = True,
                expected_runs: int | None = None) -> dict:
    result = read(root / "result.json")
    runs_count = result["rules"]["runs"]
    if expected_runs is not None and runs_count != expected_runs:
        raise AssertionError("the trial did not run each step the agreed number of times")
    inputs = read(root / "inputs/inputs.json")
    rows, texts = load_snapshot(snapshot)
    if pinned is not None and sha(snapshot / "documents.jsonl") != pinned:
        raise AssertionError("the snapshot is not the pinned fresh snapshot")
    if sha(snapshot / "documents.jsonl") != inputs["documents_sha256"] or sha(snapshot / "groups.json") != inputs["saved_groups_sha256"]:
        raise AssertionError("snapshot hashes differ from the prepared inputs")
    matrix = TfidfVectorizer(max_features=20_000, min_df=2, max_df=0.8, stop_words="english",
                             sublinear_tf=True, dtype=np.float32).fit_transform(texts).tocsr()
    del texts
    saved_matrix = sparse.load_npz(root / "inputs/matrix.npz").tocsr()
    expect("matrix hash", matrix_sha(matrix), inputs["matrix_sha256"])
    expect("saved matrix hash", matrix_sha(saved_matrix), inputs["matrix_sha256"])
    stories = stories_from(rows, matrix)
    featureless, undated = ~stories["features"], ~stories["ok"]
    exclusions = {"featureless_only": int((featureless & ~undated).sum()), "unverified_date_only": int((~featureless & undated).sum()),
                  "both": int((featureless & undated).sum()), "total": int((~stories["eligible"]).sum())}
    expect("exclusions", exclusions, inputs["exclusions"])
    scan = independent_scan(rows, matrix, stories)
    first_pair_run = read(root / "runs/pairs/r1/result.json")
    expect("pair counts", scan["counts"], result["pairs"]["counts"])
    expect("today funnel", scan["funnel"], result["today"]["funnel"])
    saved = {key: np.load(root / f"runs/pairs/r1/candidate_{key}.npy", allow_pickle=False) for key in ("i", "j", "sim")}
    if not all(np.array_equal(saved[key], scan[key]) for key in ("i", "j", "sim")):
        raise AssertionError("the saved candidate pairs differ from the independent scan")
    population = pairs_sha(scan["i"], scan["j"], scan["sim"])
    expect("candidate hash", population, result["pairs"]["candidate_sha256"])
    expect("candidate hash in run", population, first_pair_run["candidate_sha256"])
    edges = {f"{cut:.1f}": int((scan["sim"].astype(np.float64) >= cut).sum()) for cut in CUTS}
    expect("edges at cut", edges, result["pairs"]["edges_at_cut"])
    assert sum(scan["counts"][key] for key in ("dropped_ineligible", "dropped_outside_window", "dropped_by_guard",
                                                "candidate_pairs")) == scan["counts"]["raw_pairs"]

    runs = {name: [read(root / "runs" / name / f"r{r}" / "result.json") for r in range(1, runs_count + 1)]
            for name in ("pairs", "today", *ARMS)}
    expect("pair resources", {key: spread([run[key] for run in runs["pairs"]]) for key in
                              ("seconds", "peak_memory_bytes", "peak_memory_before_bytes")},
           {key: result["pairs"][key] for key in ("seconds", "peak_memory_bytes", "peak_memory_before_bytes")})

    def saved_groups(name: str) -> list[list[str]]:
        groups = [json.loads((root / "runs" / name / f"r{r}" / "groups.json").read_text()) for r in range(1, runs_count + 1)]
        for group_list, run in zip(groups, runs[name], strict=True):
            expect(f"{name} group hash", list_sha(group_list), run["groups_sha256"])
        return groups

    today_lists = saved_groups("today")
    own_today = todays_groups(rows, scan["passing"])
    if not all(group_list == own_today for group_list in today_lists) or read(snapshot / "groups.json") != own_today:
        raise AssertionError("today's saved groups differ from the independent production-rule calculation")
    today_rep = rep_of(stories["ids"], own_today)
    report = {"pairs": {**scan["counts"], "edges_at_cut": edges, "candidate_sha256": population},
              "exclusions": exclusions, "rules": {}, "stories": stories["n"], "publishers": stories["publishers"],
              "snapshot": str(snapshot)}
    expect("stories", stories["n"], inputs["stories"])
    expect("publishers", stories["publishers"], inputs["publishers"])
    today = {**metrics_of(today_rep, stories), "forbidden": forbidden_counts(today_rep, stories),
             "groups_sha256": list_sha(own_today), "funnel": scan["funnel"]}
    expect("today", {key: today[key] for key in ("groups", "grouped_stories", "largest_group", "groups_with_3_publishers",
                                                 "size_table", "forbidden", "groups_sha256", "funnel")},
           {key: result["today"][key] for key in ("groups", "grouped_stories", "largest_group", "groups_with_3_publishers",
                                                  "size_table", "forbidden", "groups_sha256", "funnel")})
    expect("today resources", {key: spread([run[key] for run in runs["today"]]) for key in
                               ("seconds", "peak_memory_bytes", "peak_memory_before_bytes")},
           {key: result["today"][key] for key in ("seconds", "peak_memory_bytes", "peak_memory_before_bytes")})
    report["rules"]["today"] = today
    table = {}
    for name in ARMS:
        saved_entry = result["arms"][name]
        arm_runs = runs[name]
        if saved_entry["status"] != "ok":
            table[name] = {"status": saved_entry["status"]}
            continue
        lists = saved_groups(name)
        rep = rep_of(stories["ids"], lists[0])
        if [stories["ids"][r] for r in rep.tolist()] != lists[0]:
            raise AssertionError(f"{name}: a group is not named by its first member")
        entry = {"status": "ok", **metrics_of(rep, stories), "forbidden": forbidden_counts(rep, stories),
                 "identical_runs": len({list_sha(group_list) for group_list in lists}) == 1,
                 "groups_sha256": list_sha(lists[0])}
        entry["ratio_to_today"] = entry["grouped_stories"] / today["grouped_stories"]
        entry["kept_from_today"] = kept_counts(today_rep, rep)
        entry["lost_from_today"] = lost_reasons(today_rep, rep, stories)
        if entry["lost_from_today"]["total"] != entry["kept_from_today"]["today_pairs"] - entry["kept_from_today"]["pairs_kept_together"]:
            raise AssertionError(f"{name}: the pairs lost from today's groups do not add up")
        entry.update({key: spread([run[key] for run in arm_runs]) for key in
                      ("seconds", "peak_memory_bytes", "peak_memory_before_bytes")})
        entry["seconds_with_pair_build_median"] = (entry["seconds"]["median"]
                                                   + statistics.median(run["seconds"] for run in runs["pairs"]))
        cut = float(name.split("-")[1])
        if name.startswith("dbscan"):
            expected = reference_dbscan(stories["n"], scan["i"], scan["j"], scan["sim"], cut)
            if not np.array_equal(expected, rep):
                raise AssertionError(f"{name}: the saved groups differ from an independent DBSCAN")
            entry["independent_dbscan_equal"] = True
            entry["details"] = dbscan_stats(stories["n"], scan, cut, rep)
        else:
            entry["details"] = piece_stats(stories["n"], scan, cut)
            if linkage_checks:
                entry["linkage_properties"] = linkage_properties(rep, cut, matrix, stories, scan)
                properties = entry["linkage_properties"]
                if (not properties["groups_inside_one_piece"] or properties["groups_with_a_forbidden_pair"]
                        or properties["groups_above_the_distance_cut"] or properties["mergeable_group_pairs"]):
                    raise AssertionError(f"{name}: the saved groups break average linkage's own properties")
        for key, value in entry["details"].items():
            expect(f"{name}.details.{key}", value, saved_entry["details"][key])
        for key in ("groups", "grouped_stories", "largest_group", "groups_with_3_publishers", "size_table", "forbidden",
                    "groups_sha256", "identical_runs", "ratio_to_today", "kept_from_today", "seconds", "peak_memory_bytes",
                    "peak_memory_before_bytes", "seconds_with_pair_build_median"):
            expect(f"{name}.{key}", entry[key], saved_entry[key])
        table[name] = entry
    report["rules"].update(table)
    selected = next((name for name in ORDER if table[name]["status"] == "ok" and table[name]["identical_runs"]
                     and table[name]["largest_group"] <= MAX_GROUP), None)
    expect("selection", selected, result["selection"]["selected"])
    report["selected"] = selected
    frozen = root / "frozen"
    if frozen.exists():
        report["frozen"] = check_frozen(root, frozen, rows, matrix, stories, scan, table, selected)
    report["verified"] = True
    return report


def check_frozen(root: Path, frozen: Path, rows, matrix, stories, scan, table, selected) -> dict:
    manifest = read(frozen / "frozen.json")
    expect("frozen rule", manifest["rule"], selected)
    expect("frozen manifest inputs", manifest["inputs"], read(root / "result.json")["inputs"])
    for name, expected in manifest["files"].items():
        expect(f"frozen file {name}", sha(frozen / name), expected)
    groups = read(frozen / "groups.json")
    expect("frozen groups hash", list_sha(groups), table[selected]["groups_sha256"])
    expect("frozen manifest groups hash", list_sha(groups), manifest["groups_sha256"])
    rep = rep_of(stories["ids"], groups)
    candidates = {key: np.load(frozen / f"candidate_{key}.npy", allow_pickle=False) for key in ("i", "j", "sim")}
    if not all(np.array_equal(candidates[key], scan[key]) for key in ("i", "j", "sim")):
        raise AssertionError("the frozen candidate pairs differ from the independent scan")
    expect("frozen candidate hash", pairs_sha(candidates["i"], candidates["j"], candidates["sim"]), manifest["candidate_sha256"])
    members: dict = {}
    for story, group in enumerate(rep.tolist()):
        members.setdefault(group, []).append(story)
    left, right, sims = [], [], []
    for story_ids in members.values():
        for position, a in enumerate(story_ids[:-1]):
            later = np.array(story_ids[position + 1:])
            left.append(np.full(len(later), a))
            right.append(later)
            sims.append(np.asarray((matrix[a] @ matrix[later].T).todense(), dtype=np.float32).ravel())
    left, right, sims = (np.concatenate(part) if part else np.empty(0) for part in (left, right, sims))
    order = np.lexsort((right, left))
    left, right, sims = left[order], right[order], sims[order].astype(np.float32)
    saved = {key: np.load(frozen / f"cogrouped_{key}.npy", allow_pickle=False) for key in ("i", "j", "sim", "gap_us", "allowed")}
    gap = np.abs(stories["times"][left] - stories["times"][right])
    usable = stories["eligible"][left] & stories["eligible"][right]
    allowed = usable & ~forbidden(stories, left, right)
    own = {"i": left.astype(np.int32), "j": right.astype(np.int32), "sim": sims,
           "gap_us": np.where(usable, gap, -1).astype(np.int64), "allowed": allowed}
    if not all(np.array_equal(saved[key], own[key]) for key in own):
        raise AssertionError("the frozen co-grouped pairs differ from an independent calculation")
    expect("frozen co-grouped count", len(left), manifest["cogrouped_pairs"])
    expect("frozen co-grouped hash", array_sha(own["i"].astype("<i4"), own["j"].astype("<i4"), own["sim"].astype("<f4"),
                                              own["gap_us"].astype("<i8"), own["allowed"].astype("u1")), manifest["cogrouped_sha256"])
    apart = rep[scan["i"]] != rep[scan["j"]]
    expect("frozen separated count", int(apart.sum()), manifest["separated_pairs"])
    expect("frozen separated hash", pairs_sha(scan["i"][apart], scan["j"][apart], scan["sim"][apart]), manifest["separated_sha256"])
    return {"rule": selected, "candidate_pairs": int(len(scan["i"])), "cogrouped_pairs": int(len(left)),
            "cogrouped_below_floor": int((sims < 0.5).sum()), "separated_pairs": int(apart.sum()),
            "hashes_checked": len(manifest["files"]) + 3}


def mb(value: float) -> str:
    return f"{value / 1e6:,.0f}"


def git_file(commit: str, relative: str) -> bytes | None:
    try:
        return subprocess.run(["git", "show", f"{commit}:{relative}"], cwd=ML.parent, capture_output=True,
                              check=True, timeout=60).stdout
    except (OSError, subprocess.SubprocessError):
        return None


def git_blob_sha(commit: str, relative: str) -> str | None:
    blob = git_file(commit, relative)
    return None if blob is None else hashlib.sha256(blob).hexdigest()


def git_changed(base: str, commit: str, paths: tuple[str, ...]) -> list[str] | None:
    try:
        done = subprocess.run(["git", "diff", "--name-only", base, commit, "--", *paths], cwd=ML.parent,
                              capture_output=True, check=True, timeout=60, text=True)
    except (OSError, subprocess.SubprocessError):
        return None
    return done.stdout.split()


def pytest_summary_counts(text: str) -> dict:
    """The counts on pytest's last summary line, such as `646 passed, 14 skipped, 88 warnings in 66.28s`."""
    summary = [line for line in text.splitlines() if re.search(r"\d+ (passed|failed|error)", line)][-1]
    counts = {"passed": 0, "skipped": 0, "failed": 0, "error": 0}
    for number, word in re.findall(r"(\d+) (passed|skipped|failed|errors?)\b", summary):
        counts[word.rstrip("s") if word.startswith("error") else word] = int(number)
    return counts


def final_checks(commit: str, root: Path, folder: Path, *, file=git_file, changed=git_changed) -> dict:
    """Read back the checks run at the final code commit. Every number comes from the saved files or from git."""
    measured = read(root / "result.json")["measured"]["commit"]
    if len(commit) != 40 or folder.name != commit[:7]:
        raise AssertionError("the check files must sit in the folder named for the final commit")
    for path in MEASURED_CODE:
        blob = file(commit, path)
        if blob is None or blob != file(measured, path):
            raise AssertionError(f"{path} differs from the measured commit")
    if changed(BASE_COMMIT, commit, ("ml/src", "ml/pyproject.toml", "ml/uv.lock")) != []:
        raise AssertionError("ml/src or a dependency file differs from main")
    blobs = {path: file(commit, path) for path in REVIEWED_CODE}
    if any(blob is None for blob in blobs.values()):
        raise AssertionError("a reviewed file is missing from the final commit")
    code = {path: hashlib.sha256(blob).hexdigest() for path, blob in blobs.items()}
    tests = len(re.findall(r"^def test_", blobs[REVIEWED_CODE[-1]].decode(), flags=re.MULTILINE))
    earlier_tests = read(root.parent / "mutations.json")["tests"]
    mutations = read(folder / "mutations.json")
    if (mutations["only"] is not None or mutations["tests"] != tests or mutations["tests_mutated"] != tests
            or mutations["caught"] != mutations["mutations"] or len(mutations["records"]) != mutations["mutations"]
            or not all(record["mutation_caught"] for record in mutations["records"])
            or not mutations["temporary_files_removed"]):
        raise AssertionError("the mutation check is not complete")
    log = pytest_summary_counts((folder / "ml-test.log").read_text(encoding="utf-8"))
    before = pytest_summary_counts((root.parent / "ml-test.log").read_text(encoding="utf-8"))
    if log["failed"] or log["error"] or log["skipped"] != before["skipped"] \
            or log["passed"] - before["passed"] != tests - earlier_tests:
        raise AssertionError("the test counts do not add up")
    rehearsal = read(folder / "rehearsal.json")
    if not (rehearsal["synthetic"] is True and rehearsal["verified"] is True and rehearsal["temporary_files_removed"] is True
            and rehearsal["articles"] == 50_000 and rehearsal["outcome"] == "selected"):
        raise AssertionError("the rehearsal did not pass")
    stress = read(folder / "stress.json")
    if not (stress["synthetic"] is True and stress["status"] == "ok" and stress["stories"] == stress["bound"] == 20_000
            and stress["details"]["pieces"] == 1 and stress["details"]["largest_piece"] == 20_000):
        raise AssertionError("the stress run did not reach the bound")
    return {"commit": commit, "measured": measured, "code": code, "tests": tests, "tests_measured": earlier_tests,
            "passed": log["passed"], "skipped": log["skipped"], "passed_measured": before["passed"],
            "mutations": mutations["mutations"],
            "rehearsal": {"articles": rehearsal["articles"], "runs_each": rehearsal["runs_each"],
                          "minutes": rehearsal["elapsed_seconds"] / 60, "load": rehearsal["load_average_before"][0]},
            "stress": {"stories": stress["stories"], "edges": stress["chain_edges"], "seconds": stress["seconds"],
                       "peak_bytes": stress["peak_memory_bytes"], "audited": stress["details"]["audited_pairs"],
                       "load": stress["load_average_before"][0]},
            "files": {name: sha(folder / name) for name in CHECK_FILES}}


def final_rows(final: dict) -> list[str]:
    rehearsal, stress = final["rehearsal"], final["stress"]
    return [
        f"- **Final code commit `{final['commit']}`:** the trial code (`ml/poc/poc5_events.py`, `ml/poc/harness.py`, "
        f"`ml/poc/poc3_clusters.py`, the three `ml/src` files it reads and `ml/uv.lock`) is byte for byte the same as at the "
        f"measured commit `{final['measured']}`. `ml/src`, `ml/pyproject.toml` and `ml/uv.lock` have no difference from `main` "
        f"at `{BASE_COMMIT[:7]}`, so no dependency was added.",
        "- Code at the final commit: " + "; ".join(f"`{path}` `{value}`" for path, value in final["code"].items()) + ".",
        f"- **Full ML suite at the final commit** (`NEWS_ENV_FILE=/nonexistent/x.env make -C ml test "
        f"TEST_ENV=NEWS_ENV_FILE=/nonexistent/x.env`): **{final['passed']:,} passed, {final['skipped']} skipped**, no failure. "
        f"At the measured commit it was {final['passed_measured']:,} passed and {final['skipped']} skipped. The difference of "
        f"{final['passed'] - final['passed_measured']} is the new POC.5 tests: {final['tests_measured']} then, {final['tests']} now.",
        f"- **Mutation check at the final commit:** {final['tests']} tests and {final['mutations']} mutations, all caught. "
        "Each mutation was run against its own test alone, and that test failed (exactly one failure, no error).",
        f"- **Rehearsal at the final commit:** {rehearsal['articles']:,} made-up stories, a separate process for every step, "
        f"{rehearsal['runs_each']} run per step, then the freeze and the independent check. It passed in "
        f"{rehearsal['minutes']:.1f} min and removed its temporary files. The 1-minute load average before it was "
        f"{rehearsal['load']:.1f}. Its groups are made up and are not a result.",
        f"- **Stress run at the final commit:** one made-up piece of {stress['stories']:,} stories (a chain of {stress['edges']:,} "
        f"candidate pairs, the largest piece the trial accepts) went through exact average linkage in {stress['seconds']:.2f} s "
        f"and peaked at {stress['peak_bytes'] / 1e9:.2f} GB ({stress['peak_bytes']:,} bytes), with {stress['audited']} pairs "
        f"checked against production's guard. The 1-minute load average before it was {stress['load']:.1f}.",
        "- Final check files: " + "; ".join(f"`{name}` `{value}`" for name, value in final["files"].items()) + ".",
    ]


def piece_stats(n: int, scan: dict, cut: float) -> dict:
    """Connected pieces of the candidate graph at a cut: stories linked by pairs at or above it."""
    keep = scan["sim"].astype(np.float64) >= cut
    parent = list(range(n))

    def find(index: int) -> int:
        while parent[index] != index:
            parent[index] = parent[parent[index]]
            index = parent[index]
        return index

    for a, b in zip(scan["i"][keep].tolist(), scan["j"][keep].tolist(), strict=True):
        parent[find(a)] = find(b)
    sizes = Counter(find(story) for story in set(scan["i"][keep].tolist()) | set(scan["j"][keep].tolist()))
    pieces = [size for size in sizes.values() if size >= 2]
    return {"edges": int(keep.sum()), "pieces": len(pieces), "stories_in_pieces": sum(pieces),
            "largest_piece": max(pieces, default=1)}


def dbscan_stats(n: int, scan: dict, cut: float, rep: np.ndarray) -> dict:
    keep = scan["sim"].astype(np.float64) >= cut
    degree = np.bincount(np.concatenate([scan["i"][keep], scan["j"][keep]]), minlength=n) + 1
    sizes = np.bincount(rep, minlength=n)
    return {"edges": int(keep.sum()), "core_stories": int((degree >= MIN_SAMPLES).sum()),
            "noise_stories": int((sizes[rep] == 1).sum()), "clusters": int((sizes >= 2).sum())}


def public_rows(report: dict, result: dict, root: Path) -> list[str]:
    """Every number and full hash that the roadmap quotes, one line each, from the independent calculation."""
    lines = [
        "| Rule | Groups | Stories in groups of two or more | Largest group | Groups with 3 or more publishers | "
        "Grouped-story ratio | Run time, s (median, range) | Peak memory, MB (median, range) |",
        "| --- | --- | --- | --- | --- | --- | --- | --- |",
    ]
    for name, entry in report["rules"].items():
        saved = result["today"] if name == "today" else result["arms"][name]
        if entry.get("status", "ok") != "ok":
            lines.append(f"| {name} | not run | - | - | - | - | - | - |")
            continue
        ratio = "1.0000" if name == "today" else f"{entry['ratio_to_today']:.4f}"
        seconds, memory = saved["seconds"], saved["peak_memory_bytes"]
        lines.append(f"| {name} | {entry['groups']:,} | {entry['grouped_stories']:,} | {entry['largest_group']:,} | "
                     f"{entry['groups_with_3_publishers']:,} | {ratio} | {seconds['median']:.2f} "
                     f"({seconds['min']:.2f}–{seconds['max']:.2f}) | "
                     f"{mb(memory['median'])} ({mb(memory['min'])}–{mb(memory['max'])}) |")
    lines += [
        "| Rule | Groups holding a forbidden pair | Forbidden pairs inside groups | Today's grouped pairs kept together | "
        "Today's grouped stories still grouped | Today's groups kept whole |",
        "| --- | --- | --- | --- | --- | --- |",
    ]
    for name, entry in report["rules"].items():
        if entry.get("status", "ok") != "ok":
            continue
        kept = entry.get("kept_from_today")
        cells = ("-", "-", "-") if kept is None else (
            f"{kept['pairs_kept_together']:,} of {kept['today_pairs']:,}",
            f"{kept['stories_still_grouped']:,} of {kept['today_grouped_stories']:,}",
            f"{kept['groups_kept_whole']:,} of {kept['today_groups']:,}")
        forbidden_ = entry["forbidden"]
        lines.append(f"| {name} | {forbidden_['groups_with_forbidden_pair']:,} | {forbidden_['forbidden_pairs']:,} | "
                     f"{cells[0]} | {cells[1]} | {cells[2]} |")
    lines += ["| Rule | Groups of 2 | Groups of 3 | Groups of 4 | Groups of 5 | Groups of 6 to 10 | Groups of 11 to 30 | "
              "Groups of 31 or more |", "| --- | --- | --- | --- | --- | --- | --- | --- |"]
    for name, entry in report["rules"].items():
        if entry.get("status", "ok") != "ok":
            continue
        sizes = entry["size_table"]
        lines.append(f"| {name} | " + " | ".join(f"{sizes[key]:,}" for key in ("2", "3", "4", "5", "6-10", "11-30", "31+")) + " |")
    lines += ["| Rule | Candidate pairs at the cut | Pieces | Stories in pieces | Largest piece |", "| --- | --- | --- | --- | --- |"]
    for name, entry in report["rules"].items():
        if name.startswith("linkage") and entry.get("details"):
            details = entry["details"]
            lines.append(f"| {name} | {details['edges']:,} | {details['pieces']:,} | {details['stories_in_pieces']:,} | "
                         f"{details['largest_piece']:,} |")
    lines += ["| Rule | Candidate pairs at the cut | Clusters | Core stories | Stories left alone as noise |",
              "| --- | --- | --- | --- | --- |"]
    for name, entry in report["rules"].items():
        if name.startswith("dbscan") and entry.get("details"):
            details = entry["details"]
            lines.append(f"| {name} | {details['edges']:,} | {details['clusters']:,} | {details['core_stories']:,} | "
                         f"{details['noise_stories']:,} |")
    stories, ex, pairs, today = report["stories"], report["exclusions"], report["pairs"], report["rules"]["today"]["funnel"]
    cuts = pairs["edges_at_cut"]
    lines += [
        f"- **Stories and exclusions:** {stories:,} stories from {report['publishers']:,} publishers. {ex['total']:,} stay alone in "
        f"every new rule: {ex['featureless_only']:,} without features, {ex['unverified_date_only']:,} without a verified date, "
        f"{ex['both']:,} with both problems.",
        f"- **Candidate pairs:** {pairs['raw_pairs']:,} pairs with cosine 0.5 or more. {pairs['dropped_ineligible']:,} dropped for an "
        f"excluded story, {pairs['dropped_outside_window']:,} for being more than 48 h apart and {pairs['dropped_by_guard']:,} by "
        f"the recurring-post guard. {pairs['candidate_pairs']:,} candidate pairs remain. Candidate pairs at each cut: "
        f"{cuts['0.7']:,} at 0.7, {cuts['0.6']:,} at 0.6 and {cuts['0.5']:,} at 0.5.",
        f"- **Today's rule on the same stories:** {today['pairs_at_or_above_cut']:,} pairs at 0.90 or more. "
        f"{today['blocked_by_guard']:,} are blocked by the guard, {today['blocked_by_title_words']:,} by the title-word test, "
        f"and {today['passing']:,} pass both tests, so the rule joins them.",
    ]
    chosen = report["selected"]
    ineligible = [f"{name} (largest group {entry['largest_group']:,})" for name, entry in report["rules"].items()
                  if name not in ("today", chosen) and entry.get("status", "ok") == "ok" and entry["largest_group"] > MAX_GROUP]
    lines.append(f"- **Selection:** {chosen or 'none'}; " + (f"the rules over {MAX_GROUP} stories are not eligible: "
                                                            f"{', '.join(ineligible)}." if ineligible else "every rule was eligible."))
    if "frozen" in report:
        frozen_ = report["frozen"]
        lines.append(f"- **Frozen for Trial B ({frozen_['rule']}):** {frozen_['candidate_pairs']:,} candidate pairs; "
                     f"{frozen_['cogrouped_pairs']:,} pairs share a group, {frozen_['cogrouped_below_floor']:,} of them below cosine 0.5; "
                     f"{frozen_['separated_pairs']:,} candidate pairs were compared and kept apart.")
    pair_seconds, pair_memory = result["pairs"]["seconds"], result["pairs"]["peak_memory_bytes"]
    lines.append(f"- **Shared pair build:** {pair_seconds['median']:.2f} s (range {pair_seconds['min']:.2f}–{pair_seconds['max']:.2f}); "
                 f"peak memory {mb(pair_memory['median'])} MB (range {mb(pair_memory['min'])}–{mb(pair_memory['max'])}).")
    lines.append("- **Today's rule:** the saved `groups.json`, the 3 runs of production `story_groups` and the independent rebuild of "
                 "the rule give the same groups.")
    arms = report["rules"]
    with_build = {name: arms[name]["seconds_with_pair_build_median"] for name in ARMS if name.startswith("linkage")}
    lines.append(f"- **Average linkage with the pair build:** {with_build['linkage-0.7']:.2f} s at cut 0.7, "
                 f"{with_build['linkage-0.6']:.2f} s at 0.6 and {with_build['linkage-0.5']:.2f} s at 0.5 "
                 "(the median pair build plus the median rule time).")
    if all(arms[name].get("independent_dbscan_equal") for name in ARMS if name.startswith("dbscan")):
        lines.append("- **Independent DBSCAN check:** the independent code gives the same groups as all 3 DBSCAN rules.")
    checked = {name: arms[name]["linkage_properties"]["adjacent_group_pairs_checked"] for name in ARMS
               if name.startswith("linkage") and "linkage_properties" in arms[name]}
    if len(checked) == 3:
        lines.append(f"- **Independent average-linkage check:** it checked {checked['linkage-0.7']:,} neighbouring group pairs at cut 0.7, "
                     f"{checked['linkage-0.6']:,} at 0.6 and {checked['linkage-0.5']:,} at 0.5. None could still merge, no group holds a "
                     "forbidden pair, and no group's mean distance is above 1 minus the cut.")
    for name in ARMS:
        if name.startswith("linkage") and arms[name].get("lost_from_today"):
            lost = arms[name]["lost_from_today"]
            lines.append(f"- **Today's grouped pairs not kept by {name}:** {lost['total']:,}: {lost['more_than_48_h_apart']:,} more "
                         f"than 48 h apart, {lost['blocked_by_guard']:,} blocked by the guard, {lost['excluded_story']:,} with an "
                         f"excluded story and {lost['allowed_but_kept_apart']:,} allowed but kept apart.")
    lines += hash_lines(report, result, root)
    if report.get("final"):
        lines += final_rows(report["final"])
    return lines


def hash_lines(report: dict, result: dict, root: Path) -> list[str]:
    """Full SHA-256 values, recalculated here from the saved files or from the measured commit."""
    lines = []
    commit = result["measured"]["commit"]
    code = [("ml/poc/poc5_events.py", "poc/poc5_events.py"), ("ml/poc/harness.py", "poc/harness.py"),
            ("ml/poc/poc3_clusters.py", "poc/poc3_clusters.py"), ("ml/src/newsrec/model.py", "src/newsrec/model.py"),
            ("ml/src/newsmlv2/dedup.py", "src/newsmlv2/dedup.py"), ("ml/src/newsrec/data.py", "src/newsrec/data.py")]
    found = [(path, git_blob_sha(commit, path), saved) for path, saved in code]
    lock = git_blob_sha(commit, "ml/uv.lock")
    if all(value for _, value, _ in found) and lock:
        for path, value, saved in found:
            expect(f"code hash {path}", value, result["startup"]["code_sha256"][saved])
        expect("lock hash", lock, result["startup"]["uv_lock_sha256"])
        lines.append("- Code at the measured commit: " + "; ".join(f"`{path}` `{value}`" for path, value, _ in found)
                     + f"; `ml/uv.lock` `{lock}`.")
    inputs, pairs = result["inputs"], report["pairs"]
    lines.append(f"- Inputs: saved `groups.json` `{sha(Path(report['snapshot']) / 'groups.json')}`; grouping matrix (hash of its "
                 f"shape, indptr, indices and data) `{inputs['matrix_sha256']}`; candidate pairs (hash of the three arrays) "
                 f"`{pairs['candidate_sha256']}`.")
    lines.append("- Group lists (SHA-256 of the JSON list of group IDs): " + "; ".join(
        f"{name} `{entry['groups_sha256']}`" for name, entry in report["rules"].items() if entry.get("status", "ok") == "ok") + ".")
    frozen = root / "frozen"
    if frozen.exists():
        manifest = read(frozen / "frozen.json")
        lines.append(f"- Frozen for Trial B: assignments `{manifest['groups_sha256']}`; candidate pairs `{manifest['candidate_sha256']}`; "
                     f"co-grouped pairs `{manifest['cogrouped_sha256']}`; compared-but-separated pairs `{manifest['separated_sha256']}`; "
                     f"`frozen.json` `{sha(frozen / 'frozen.json')}`.")
        lines.append("- Frozen files: " + "; ".join(f"`{name}` `{sha(frozen / name)}`" for name in sorted(manifest["files"])) + ".")
    lines.append(f"- Results: `result.json` `{sha(root / 'result.json')}`; `selection.json` `{sha(root / 'selection.json')}`; "
                 f"`inputs/inputs.json` `{sha(root / 'inputs/inputs.json')}`.")
    checks = [(name, root.parent / name) for name in ("mutations.json", "rehearsal.json", "ml-test.log")]
    if all(path.is_file() for _, path in checks):
        lines.append("- Checks: " + "; ".join(f"`{name}` `{sha(path)}`" for name, path in checks) + ".")
    return lines


def main() -> None:
    import argparse
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("root", type=Path)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--snapshot", type=Path, default=ML / "artifacts/recommender/poc-20261207T171019Z")
    parser.add_argument("--roadmap", action="store_true", help="also check that every generated results row is in the roadmap")
    parser.add_argument("--final", help="the final code commit (full SHA or a name git resolves); its checks are read back from "
                                        "ml/artifacts/poc/poc-5/<first 7 characters>/")
    args = parser.parse_args()
    if os.environ.get("NEWS_ENV_FILE") != "/nonexistent/x.env":
        raise RuntimeError("set NEWS_ENV_FILE=/nonexistent/x.env")
    root = args.root.resolve()
    allowed = (ML / "artifacts/poc/poc-5").resolve()
    if not root.is_relative_to(allowed) or root == allowed:
        raise ValueError("only a private POC.5 folder is allowed")
    report = recalculate(root, args.snapshot, pinned="8a32304d5d9b7d404468aff717168643be4afb0af0821314beb8498649e6efe1",
                         expected_runs=3)
    if args.final:
        full = subprocess.run(["git", "rev-parse", "--verify", f"{args.final}^{{commit}}"], cwd=ML.parent,
                              capture_output=True, check=True, text=True, timeout=60).stdout.strip()
        report["final"] = final_checks(full, root, allowed / full[:7])
    report["public_rows"] = public_rows(report, read(root / "result.json"), root)
    if args.roadmap:
        roadmap = (ML.parent / "docs/project/roadmap.md").read_text(encoding="utf-8")
        missing = [line for line in report["public_rows"] if line not in roadmap]
        if missing:
            raise AssertionError(f"{len(missing)} public result lines differ from the independent calculation")
        report["public_rows_verified"] = True
    output = args.output.resolve()
    if not output.is_relative_to(root) or output == root:
        raise ValueError("verification output must be a new file inside the private folder")
    with output.open("x", encoding="utf-8") as stream:
        json.dump(report, stream, sort_keys=True, indent=2, allow_nan=False)
        stream.write("\n")
    print(json.dumps({"verified": True, "selected": report["selected"],
                      "rules": {name: {key: entry[key] for key in ("groups", "grouped_stories", "largest_group") if key in entry}
                                for name, entry in report["rules"].items()}}))


if __name__ == "__main__":
    main()
