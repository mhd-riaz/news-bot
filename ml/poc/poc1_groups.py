"""POC.1: does dropping pairs below the 0.90 cut in NumPy make story grouping faster, with the same groups?

Run from ml/:
  uv run --no-sync python poc/poc1_groups.py random-sets --output artifacts/poc/poc-1/<id>
  uv run --no-sync python poc/poc1_groups.py trial <snapshot>... --output artifacts/poc/poc-1/<id>
The old function is `newsrec.model.story_groups`, unchanged. It reads snapshots and writes only under
ml/artifacts/, which git ignores. It never touches the news database.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import random
import resource
import statistics
import subprocess
import sys
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

import numpy as np
from scipy import sparse
from sklearn.feature_extraction.text import TfidfVectorizer
from threadpoolctl import threadpool_limits

sys.path.insert(0, str(Path(__file__).resolve().parent))
import harness  # noqa: E402  (sits next to this file)
from newsmlv2.dedup import Doc, is_recurring_template  # noqa: E402
from newsrec.data import ROOT, documents, read_json, write_json  # noqa: E402
from newsrec.model import story_groups  # noqa: E402

CUT = 0.90  # the roadmap's POC.1 bar and newsrec.model.story_groups share this cut
BATCH = 64
SEED = 20261207  # development seed (not the C13 acceptance seed)
RUNS = 3
# Bars written in the roadmap before any run (POC.1 task); never changed here.
MIN_SPEEDUP, MAX_MEMORY_RATIO, BIG = 5.0, 1.20, 30_000
ARTIFACTS = ROOT.parent


def story_groups_fast(rows: list[dict], matrix: sparse.csr_matrix) -> list[str]:
    """`story_groups` with the similarity cut and the later-article test done in NumPy.

    Only pairs that can merge reach the Python loop. A group's root is its smallest member
    position, so the order of merges cannot change the result.
    """
    parent = list(range(len(rows)))

    def find(index: int) -> int:
        while parent[index] != index:
            parent[index] = parent[parent[index]]
            index = parent[index]
        return index

    def union(a: int, b: int) -> None:
        a, b = find(a), find(b)
        parent[max(a, b)] = min(a, b)

    docs = [
        Doc(row["id"], row["text"], row["publisher"],
            datetime.fromisoformat(row["published_at"]) if row["published_at"] else None)
        for row in rows
    ]
    exact: dict[tuple[str, str], int] = {}
    for i, row in enumerate(rows):
        for name in ("normalized_url", "content_hash"):
            value = row.get(name)
            if not value:
                continue
            key = (name, value)
            if key in exact:
                union(i, exact[key])
            exact[key] = i

    for start in range(0, len(rows), BATCH):
        scores = (matrix[start:start + BATCH] @ matrix.T).tocoo()
        # `~(x < cut)`, not `x >= cut`, so a NaN score is kept exactly as the old loop kept it.
        keep = (scores.col > scores.row.astype(np.int64) + start) & ~(scores.data < CUT)
        for offset, j in zip(scores.row[keep], scores.col[keep], strict=True):
            i = start + int(offset)
            j = int(j)
            if is_recurring_template(docs[i], docs[j]):
                continue
            left = set(rows[i]["title"].lower().split())
            right = set(rows[j]["title"].lower().split())
            if len(left & right) >= min(4, len(left), len(right)):
                union(i, j)
    return [rows[find(i)]["id"] for i in range(len(rows))]


def random_set(seed: int) -> list[dict]:
    """One small made-up set: copies, near copies, recurring posts, missing dates, equal URLs and hashes."""
    rng = random.Random(seed)
    vocabulary = [f"w{n}" for n in range(300)]
    publishers = ["North", "East", "South", "West"]
    origin = datetime(2026, 8, 1, tzinfo=timezone.utc)
    stories = [
        {"text": rng.sample(vocabulary, rng.randint(25, 60)), "title": rng.sample(vocabulary, rng.randint(2, 8))}
        for _ in range(rng.randint(4, 14))
    ]
    rows: list[dict] = []
    for n in range(rng.randint(20, 90)):
        story = rng.choice(stories)
        text = list(story["text"])
        for position in rng.sample(range(len(text)), rng.randint(0, max(1, len(text) // 6))):
            text[position] = rng.choice(vocabulary)  # near copies: a few changed words
        title = list(story["title"])
        for position in rng.sample(range(len(title)), rng.randint(0, min(2, len(title)))):
            title[position] = rng.choice(vocabulary)
        published = None if rng.random() < 0.15 else origin + timedelta(hours=rng.randint(0, 96))
        rows.append({
            "id": f"a{n:03}", "title": " ".join(title).upper(), "text": " ".join(text),
            "publisher": rng.choice(publishers),
            "published_at": published.isoformat() if published else None,
            "normalized_url": f"https://example.test/{n}", "content_hash": f"h{n}",
        })
        if rows[:-1] and rng.random() < 0.08:
            rows[-1]["normalized_url"] = rng.choice(rows[:-1])["normalized_url"]
        if rows[:-1] and rng.random() < 0.08:
            rows[-1]["content_hash"] = rng.choice(rows[:-1])["content_hash"]
    return rows


def small_matrix(rows: list[dict]) -> sparse.csr_matrix:
    return TfidfVectorizer(sublinear_tf=True, dtype=np.float32).fit_transform(
        [row["text"] for row in rows]
    ).tocsr()


def random_sets(count: int) -> dict:
    """Compare old and new on `count` seeded sets, and count the cases the sets exercised."""
    different = []
    totals = {"articles": 0, "pairs_at_or_above_cut": 0, "pairs_just_below_cut": 0,
              "recurring_blocked": 0, "pairs_with_missing_date": 0, "equal_url_or_hash_rows": 0,
              "groups_merged_away": 0}
    for number in range(count):
        rows = random_set(SEED + number)
        matrix = small_matrix(rows)
        old, new = story_groups(rows, matrix), story_groups_fast(rows, matrix)
        if old != new:
            different.append(number)
        scores = (matrix @ matrix.T).toarray()
        docs = [Doc(r["id"], r["text"], r["publisher"],
                    datetime.fromisoformat(r["published_at"]) if r["published_at"] else None) for r in rows]
        totals["articles"] += len(rows)
        totals["groups_merged_away"] += len(rows) - len(set(old))
        totals["equal_url_or_hash_rows"] += (
            len(rows) - len({r["normalized_url"] for r in rows})
            + len(rows) - len({r["content_hash"] for r in rows})
        )
        for i, j in zip(*np.triu_indices(len(rows), k=1), strict=True):
            if scores[i, j] >= CUT:
                totals["pairs_at_or_above_cut"] += 1
                totals["recurring_blocked"] += is_recurring_template(docs[i], docs[j])
                totals["pairs_with_missing_date"] += docs[i].published_at is None or docs[j].published_at is None
            elif scores[i, j] >= CUT - 0.05:
                totals["pairs_just_below_cut"] += 1
    return {"sets": count, "seed_first": SEED, "sets_with_different_groups": different,
            "identical_every_set": not different, "cases": totals,
            **harness.provenance("numpy", "scipy", "scikit-learn")}


def peak_memory() -> int:
    """Highest memory this process has held, in bytes (macOS reports bytes, Linux kilobytes)."""
    peak = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
    return peak if sys.platform == "darwin" else peak * 1024


def one_run(snapshot: Path, matrix_path: Path, variant: str) -> dict:
    """One timed call of one version, in its own process so peak memory is its own."""
    rows = documents(snapshot)
    matrix = sparse.load_npz(matrix_path).tocsr()
    function = {"old": story_groups, "new": story_groups_fast}[variant]
    before = peak_memory()
    started = time.perf_counter()
    with threadpool_limits(limits=4):
        groups = function(rows, matrix)
    seconds = time.perf_counter() - started
    return {
        "variant": variant, "seconds": seconds, "peak_memory_before": before,
        "peak_memory": peak_memory(), "articles": len(rows), "groups": len(set(groups)),
        "groups_sha256": hashlib.sha256(json.dumps(groups).encode()).hexdigest(),
        "equals_saved_groups": groups == read_json(snapshot / "groups.json"), "threads": 4,
    }


def inside_artifacts(path: Path) -> bool:
    return path.resolve().is_relative_to(ARTIFACTS.resolve())


def score_bar(report: dict) -> dict:
    """Score the roadmap's POC.1 bar from the saved runs of each snapshot.

    The bar says "median" for time but not for memory, so memory is scored both ways. If only one
    way passes, the verdict is "unresolved" and the owner decides the basis. Nothing here changes a bar.
    """
    ratios = {}
    for name, snapshot in report.items():
        peaks = {v: [r["peak_memory"] for r in snapshot["runs"] if r["variant"] == v] for v in ("old", "new")}
        ratios[name] = {"median": statistics.median(peaks["new"]) / statistics.median(peaks["old"]),
                        "worst": max(peaks["new"]) / max(peaks["old"])}
    big = [v for v in report.values() if v["articles"] >= BIG]
    same = all(v["identical_every_run"] for v in report.values())
    saved = all(v["all_equal_saved_groups"] for v in report.values())
    fast = bool(big and min(v["median_speedup"] for v in big) >= MIN_SPEEDUP)
    medians_ok = max(r["median"] for r in ratios.values()) <= MAX_MEMORY_RATIO
    worst_ok = max(r["worst"] for r in ratios.values()) <= MAX_MEMORY_RATIO
    if not (same and saved and fast) or not (medians_ok or worst_ok):
        verdict = "not met"
    elif medians_ok and worst_ok:
        verdict = "met"
    else:
        verdict = "unresolved: memory passes on one basis only"
    return {
        "identical_every_run": same, "identical_to_saved_groups": saved,
        "min_speedup_on_30k_snapshots": min((v["median_speedup"] for v in big), default=None),
        "speedup_bar": MIN_SPEEDUP, "memory_ratios": ratios, "memory_ratio_bar": MAX_MEMORY_RATIO,
        "max_memory_ratio_of_medians": max(r["median"] for r in ratios.values()),
        "max_worst_run_memory_ratio": max(r["worst"] for r in ratios.values()),
        "met_on_medians": bool(same and saved and fast and medians_ok),
        "met_on_worst_runs": bool(same and saved and fast and worst_ok),
        "verdict": verdict,
    }


def rescore(source: Path, output: Path) -> dict:
    """Score a saved trial result again, without running anything, and list each run's memory growth."""
    if not inside_artifacts(output):
        raise ValueError(f"the output must be inside {ARTIFACTS}, which git ignores")
    if output.exists():
        raise FileExistsError(output)
    saved = read_json(source)
    growth = {
        name: {variant: sorted(round((r["peak_memory"] - r["peak_memory_before"]) / 1e6, 1)
                               for r in snapshot["runs"] if r["variant"] == variant)
               for variant in ("old", "new")}
        for name, snapshot in saved["snapshots"].items()
    }
    result = {"source_sha256": harness.digest(source), "source_commit": saved["commit"],
              "bar": score_bar(saved["snapshots"]), "memory_growth_mb_above_load_peak": growth,
              **harness.provenance("numpy", "scipy", "scikit-learn")}
    output.mkdir(parents=True)
    write_json(output / "result.json", result)
    return result


def trial(snapshots: list[Path], output: Path) -> dict:
    """Old and new, RUNS times each, on every snapshot; one fresh process per run."""
    if not inside_artifacts(output):
        raise ValueError(f"the output must be inside {ARTIFACTS}, which git ignores")
    if output.exists():
        raise FileExistsError(output)
    output.mkdir(parents=True)
    report = {}
    for snapshot in snapshots:
        rows = documents(snapshot)
        started = time.perf_counter()
        matrix = harness.grouping_matrix(rows)
        build_seconds = time.perf_counter() - started
        matrix_path = output / f"{snapshot.name}.matrix.npz"
        sparse.save_npz(matrix_path, matrix)
        runs = []
        for _ in range(RUNS):
            for variant in ("old", "new"):
                completed = subprocess.run(
                    [sys.executable, str(Path(__file__).resolve()), "run", str(snapshot),
                     "--matrix", str(matrix_path), "--variant", variant],
                    capture_output=True, text=True,
                )
                if completed.returncode:
                    raise RuntimeError(f"a {variant} run failed:\n{completed.stderr[-2000:]}")
                runs.append(json.loads(completed.stdout))
        by = {name: [r for r in runs if r["variant"] == name] for name in ("old", "new")}
        old_s, new_s = (statistics.median(r["seconds"] for r in by[n]) for n in ("old", "new"))
        old_m, new_m = (statistics.median(r["peak_memory"] for r in by[n]) for n in ("old", "new"))
        report[snapshot.name] = {
            "articles": len(rows), "matrix_build_seconds": round(build_seconds, 2),
            "matrix_sha256": harness.digest(matrix_path),
            "snapshot_sha256": harness.digest(snapshot / "documents.jsonl"),
            "runs": runs,
            "identical_every_run": len({r["groups_sha256"] for r in runs}) == 1,
            "all_equal_saved_groups": all(r["equals_saved_groups"] for r in runs),
            "median_seconds": {"old": old_s, "new": new_s}, "median_speedup": old_s / new_s,
            "median_peak_memory": {"old": old_m, "new": new_m}, "memory_ratio": new_m / old_m,
        }
    bar = score_bar(report)
    result = {"snapshots": report, "bar": bar, "runs_each": RUNS,
              **harness.provenance("numpy", "scipy", "scikit-learn")}
    write_json(output / "result.json", result)
    return result


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawTextHelpFormatter)
    parser.add_argument("command", choices=("random-sets", "trial", "rescore", "run"))
    parser.add_argument("snapshots", nargs="*", type=Path)
    parser.add_argument("--output", type=Path)
    parser.add_argument("--source", type=Path)
    parser.add_argument("--matrix", type=Path)
    parser.add_argument("--variant", choices=("old", "new"))
    parser.add_argument("--count", type=int, default=100)
    args = parser.parse_args()
    if args.output is not None and not inside_artifacts(args.output):
        parser.error(f"--output must be inside {ARTIFACTS}, which git ignores")
    if args.command == "random-sets":
        if args.output is None:
            parser.error("random-sets needs --output")
        if args.output.exists():
            raise FileExistsError(args.output)
        result = random_sets(args.count)
        args.output.mkdir(parents=True)
        write_json(args.output / "result.json", result)
    elif args.command == "trial":
        if args.output is None or not args.snapshots:
            parser.error("trial needs snapshots and --output")
        result = trial(args.snapshots, args.output)
    elif args.command == "rescore":
        if args.output is None or args.source is None:
            parser.error("rescore needs --source (a trial result.json) and --output")
        result = rescore(args.source, args.output)
    else:
        if len(args.snapshots) != 1 or args.matrix is None or args.variant is None:
            parser.error("run needs one snapshot, --matrix and --variant")
        result = one_run(args.snapshots[0], args.matrix, args.variant)
    print(json.dumps(result, indent=2))


if __name__ == "__main__":
    main()
