"""POC.3: do full K-Means restarts make the content groups steadier than MiniBatch K-Means?

From ml/, with NEWS_ENV_FILE set to a file that does not exist:
  NEWS_ENV_FILE=/nonexistent/x.env uv run --no-sync python poc/poc3_clusters.py trial \\
      artifacts/recommender/<snapshot> ... --output artifacts/poc/poc-3/<commit>
It reads saved snapshots only: vectors, training masks and story IDs. The documents file that holds the
IDs also holds article text; it is parsed in memory and only the IDs are kept. It never touches the news
database or labels, and every output stays private under ml/artifacts/.
"""

from __future__ import annotations

import argparse
import hashlib
import itertools
import json
import os
import platform
import subprocess
import sys
import time
from pathlib import Path
from typing import Callable

import numpy as np
from scipy.optimize import linear_sum_assignment
from sklearn.cluster import KMeans, MiniBatchKMeans
from sklearn.metrics import adjusted_rand_score, silhouette_score
from threadpoolctl import threadpool_info, threadpool_limits

sys.path.insert(0, str(Path(__file__).resolve().parent))
import harness  # noqa: E402  (sits next to this file)
from newsrec.data import SEED as PRODUCTION_SEED  # noqa: E402
from newsrec.data import digest, documents, read_json, write_json  # noqa: E402

HERE = Path(__file__).resolve()
ML = HERE.parents[1]
OUTPUT_ROOT = ML / "artifacts/poc/poc-3"
SEED = 20261207  # development seed (not the C13 acceptance seed)
SEEDS = tuple(SEED + offset for offset in range(10))
GROUPS, THREADS = 8, 4  # `newsrec.model.train` fits 8 groups inside threadpool_limits(limits=4)
SILHOUETTE_STORIES, DRAWS = 6_000, 10_000
METHODS = {
    "minibatch-5": ("minibatch", 5), "kmeans-10": ("kmeans", 10),
    "kmeans-25": ("kmeans", 25), "kmeans-50": ("kmeans", 50),
}
TODAY = "minibatch-5"
CANDIDATES = tuple(name for name in METHODS if name != TODAY)
# Bars written in the roadmap (POC.3 task and D22) before any run; never changed here.
MIN_SEED_ARI, SILHOUETTE_MARGIN, MAX_FIT_SECONDS = 0.80, 0.002, 5.0
MIN_REBUILD_ARI, MAX_REBUILD_CHANGED = 0.80, 0.10
SNAPSHOTS = ("stories-local-20261122T105200Z", "demo-20261124T082508Z", "demo-20261124T084052Z")
REBUILD_PAIR = SNAPSHOTS[1:]
EXPECTED_SHARED = 18_096
DOCUMENT_SHA256 = {  # POC.0's public record of each snapshot's documents.jsonl
    "stories-local-20261122T105200Z": "4da3f2658e6129bdadc01a3d28774cbcb69db072a1772e461ffc016715ec447d",
    "demo-20261124T082508Z": "7815666b386e7e2462318f6cee5ca9195390eb04bdb17158a8c710c745dbbd23",
    "demo-20261124T084052Z": "d4cb8ffc7404cce6b07fe725776ab8cee1deeda1960694a766247a58110e36b2",
}
LIBRARIES = (*harness.LIBRARIES, "threadpoolctl")
LIMITS = [
    "One macOS arm64 machine and 4 threads. Fit time is one fit() call in a fresh process, "
    "not a service request, and it excludes imports, loading, predict and metrics.",
    "The rebuild compares two snapshots whose neural vectors were trained separately, so it "
    "mixes clustering change with a change of representation; it is one pair of snapshots.",
    "Intervals resample the 10 seeds only. The 6,000 silhouette stories, the three snapshots and "
    "the 10 seeds are fixed choices.",
    "The groups are judged by agreement, tightness and speed only. No labels or grades: whether "
    "the groups are better topics is not measured.",
    "Production parity is not shown: the classifier and ranker images were not run.",
]


def machine_details() -> dict:
    details = {"platform": platform.platform(), "machine": platform.machine(), "cpu_count": os.cpu_count()}
    if sys.platform == "darwin":
        for key, name in (("cpu_brand", "machdep.cpu.brand_string"), ("memory_bytes", "hw.memsize")):
            try:
                details[key] = subprocess.run(
                    ["sysctl", "-n", name], capture_output=True, text=True, check=True, timeout=10,
                ).stdout.strip()
            except (OSError, subprocess.SubprocessError):
                details[key] = None
    return details


STARTUP = {**harness.provenance(*LIBRARIES), "trial_sha256": digest(HERE),
           "uv_lock_sha256": digest(ML / "uv.lock"), **machine_details()}
# What every child of one trial must share with its parent.
SAME_IN_EVERY_RUN = ("commit", "harness_sha256", "trial_sha256", "uv_lock_sha256", "python",
                     *LIBRARIES, "platform", "machine", "cpu_count")


def output_directory(path: Path) -> Path:
    """A new folder inside ml/artifacts/poc/poc-3/<first seven commit characters>/."""
    commit = STARTUP["commit"]
    if not commit:
        raise RuntimeError("the commit is unknown")
    path, root = path.resolve(), OUTPUT_ROOT.resolve()
    if not path.is_relative_to(root) or path == root:
        raise ValueError(f"output must be below {OUTPUT_ROOT}")
    if path.relative_to(root).parts[0] != commit[:7]:
        raise ValueError("output must sit in a folder named with the first seven commit characters")
    if path.exists():
        raise FileExistsError(path)
    return path


def ensure_clean() -> None:
    if STARTUP["commit"] is None or STARTUP["code_changed_since_commit"] is not False:
        raise RuntimeError("commit the code before running a trial")
    if harness._git("status", "--porcelain") != "":
        raise RuntimeError("the trial needs a clean worktree")


def require_no_env_file() -> None:
    value = os.environ.get("NEWS_ENV_FILE")
    if not value or Path(value).exists():
        raise SystemExit("set NEWS_ENV_FILE to a file that does not exist, for example /nonexistent/x.env")


def load_inputs(snapshot: Path) -> tuple[np.ndarray, np.ndarray]:
    """The vectors and training mask that `newsrec.model.train` clusters; both methods read them here."""
    vectors = np.load(snapshot / "neural.npy", allow_pickle=False)
    train = np.load(snapshot / "train.npy", allow_pickle=False)
    if (vectors.dtype != np.float32 or vectors.ndim != 2
            or train.dtype != np.bool_ or train.shape != (len(vectors),)):
        raise ValueError("unexpected saved vectors or training mask")
    if not np.isfinite(vectors).all():
        raise ValueError("saved vectors contain invalid values")
    if int(train.sum()) < GROUPS:
        raise ValueError("too few training stories for the groups")
    return vectors, train


def make_model(method: str, seed: int):
    kind, n_init = METHODS[method]
    if kind == "minibatch":  # the call in newsrec.model.train
        return MiniBatchKMeans(n_clusters=GROUPS, random_state=seed, n_init=n_init, batch_size=512)
    return KMeans(n_clusters=GROUPS, n_init=n_init, random_state=seed, init="k-means++",
                  max_iter=300, tol=1e-4, algorithm="lloyd")


def one_run(snapshot: Path, output: Path, method: str, seed: int, *, purpose: str = "trial") -> dict:
    """One fit in its own process: fit on the training rows, then give every story a group."""
    output = output_directory(output)
    vectors, train = load_inputs(snapshot)
    fit_rows = vectors[train]
    model = make_model(method, seed)
    load_before = os.getloadavg()[0]
    with threadpool_limits(limits=THREADS):
        pools = [{key: pool[key] for key in ("internal_api", "num_threads")} for pool in threadpool_info()]
        started = time.perf_counter()
        model.fit(fit_rows)
        fit_seconds = time.perf_counter() - started
        started = time.perf_counter()
        labels = model.predict(vectors)
        predict_seconds = time.perf_counter() - started
    output.mkdir(parents=True)
    np.save(output / "labels.npy", labels.astype(np.int8), allow_pickle=False)
    np.save(output / "centers.npy", np.asarray(model.cluster_centers_), allow_pickle=False)
    result = {
        "snapshot": snapshot.name, "method": method, "seed": seed, "purpose": purpose,
        "parameters": model.get_params(), "threads": THREADS, "thread_pools": pools,
        "fit_seconds": fit_seconds, "predict_seconds": predict_seconds,
        "articles": len(vectors), "fit_stories": int(train.sum()), "inertia": float(model.inertia_),
        "load_average_before": load_before, "load_average_after": os.getloadavg()[0],
        "neural_sha256": digest(snapshot / "neural.npy"), "train_sha256": digest(snapshot / "train.npy"),
        "labels_sha256": digest(output / "labels.npy"), "centers_sha256": digest(output / "centers.npy"),
        **STARTUP,
    }
    write_json(output / "result.json", result)
    return result


def run_child(snapshot: Path, output: Path, method: str, seed: int, purpose: str) -> None:
    command = [sys.executable, str(HERE), "run", str(snapshot), "--output", str(output),
               "--method", method, "--seed", str(seed), "--purpose", purpose]
    environment = {**os.environ, "NEWS_ENV_FILE": "/nonexistent/x.env"}
    completed = subprocess.run(command, env=environment, capture_output=True, text=True)
    if completed.returncode:
        message = f"child failed: {method} seed {seed} on {snapshot.name}"
        try:
            error = output_directory(output.with_name(output.name + ".stderr.txt"))  # the log obeys the same guard
        except (ValueError, FileExistsError):
            raise RuntimeError(f"{message}; no log was written, as its path is not a new private path") from None
        error.parent.mkdir(parents=True, exist_ok=True)
        error.write_text(completed.stderr, encoding="utf-8")
        raise RuntimeError(f"{message}; details in {error}")


def story_ids(snapshot: Path) -> list[str]:
    """Story IDs in row order. The documents file also holds article text: it is parsed and dropped."""
    return [row["id"] for row in documents(snapshot)]  # checks the snapshot's digest, count and unique IDs


def shared_positions(first: list[str], second: list[str]) -> tuple[np.ndarray, np.ndarray]:
    """Row positions, in each snapshot, of the stories that both hold, in the first one's order."""
    if len(set(first)) != len(first) or len(set(second)) != len(second):
        raise ValueError("duplicate story ID")
    where = {story: position for position, story in enumerate(second)}
    pairs = [(position, where[story]) for position, story in enumerate(first) if story in where]
    return (np.array([a for a, _ in pairs], dtype=np.int64), np.array([b for _, b in pairs], dtype=np.int64))


def match_groups(first: np.ndarray, second: np.ndarray) -> dict:
    """Hungarian matching: pair each group of one build with one group of the other so that the
    most stories are matched. A story has changed when its group is not the match of its first group."""
    if first.shape != second.shape or first.ndim != 1:
        raise ValueError("both builds must give the same stories one group each")
    groups_a, rows = np.unique(first, return_inverse=True)
    groups_b, columns = np.unique(second, return_inverse=True)
    overlap = np.zeros((len(groups_a), len(groups_b)), dtype=np.int64)
    np.add.at(overlap, (rows, columns), 1)
    left, right = linear_sum_assignment(overlap, maximize=True)
    matched = int(overlap[left, right].sum())
    stories = len(first)
    return {"stories": stories, "matched": matched, "changed": stories - matched,
            "share_changed": (stories - matched) / stories if stories else None,
            "pairs": [[int(groups_a[a]), int(groups_b[b])] for a, b in zip(left, right, strict=True)]}


def rebuild(first: np.ndarray, second: np.ndarray, where_first: np.ndarray, where_second: np.ndarray) -> dict:
    """Agreement of two builds on the stories both snapshots hold."""
    left, right = first[where_first], second[where_second]
    return {"ari": float(adjusted_rand_score(left, right)), **match_groups(left, right)}


def wcss(vectors: np.ndarray, labels: np.ndarray, centers: np.ndarray, rows: np.ndarray | None = None) -> float:
    """Total squared distance from each story to the centre of its group, added in float64."""
    if rows is not None:
        vectors, labels = vectors[rows], labels[rows]
    gap = vectors.astype(np.float64) - centers.astype(np.float64)[labels]
    return float(np.einsum("ij,ij->", gap, gap))


def silhouette_positions(count: int, size: int = SILHOUETTE_STORIES, seed: int = SEED) -> np.ndarray:
    """The fixed stories silhouette is measured on: drawn once, the same for every method and seed."""
    return np.sort(np.random.default_rng(seed).choice(count, size=min(size, count), replace=False))


def silhouette(vectors: np.ndarray, labels: np.ndarray, positions: np.ndarray) -> float | None:
    chosen = labels[positions]
    if len(np.unique(chosen)) < 2:
        return None
    return float(silhouette_score(vectors[positions], chosen, metric="euclidean"))


def run_metrics(vectors: np.ndarray, train: np.ndarray, labels: np.ndarray, centers: np.ndarray,
                samples: dict[str, np.ndarray]) -> dict:
    labels = labels.astype(np.int64)
    if labels.min() < 0 or labels.max() >= GROUPS:
        raise ValueError("a group number is outside the eight groups")
    sizes = {"all": np.bincount(labels, minlength=GROUPS), "train": np.bincount(labels[train], minlength=GROUPS)}
    return {
        "wcss_all": wcss(vectors, labels, centers), "wcss_train": wcss(vectors, labels, centers, np.flatnonzero(train)),
        **{f"silhouette_{name}": silhouette(vectors, labels, positions) for name, positions in samples.items()},
        **{f"sizes_{name}": sorted((int(n) for n in counts), reverse=True) for name, counts in sizes.items()},
        "empty_group": bool((sizes["all"] == 0).any() or (sizes["train"] == 0).any()),
    }


def ari_matrix(labelings: list[np.ndarray]) -> np.ndarray:
    matrix = np.eye(len(labelings))
    for i, j in itertools.combinations(range(len(labelings)), 2):
        matrix[i, j] = matrix[j, i] = adjusted_rand_score(labelings[i], labelings[j])
    return matrix


def mean_pair_ari(matrix: np.ndarray) -> float:
    return float(matrix[np.triu_indices(len(matrix), 1)].mean())


def bootstrap_interval(values: list[float], *, draws: int = DRAWS, seed: int = SEED) -> list[float]:
    """95% percentile interval of the mean, redrawing the seeds with replacement."""
    values = np.asarray(values, dtype=np.float64)
    picks = np.random.default_rng(seed).integers(0, len(values), size=(draws, len(values)))
    low, high = np.percentile(values[picks].mean(axis=1), [2.5, 97.5])
    return [float(low), float(high)]


def bootstrap_difference(values: list[float], reference: list[float], *,
                         draws: int = DRAWS, seed: int = SEED) -> list[float]:
    """95% interval of the difference of two means; each method's seeds are redrawn independently."""
    values, reference = np.asarray(values, dtype=np.float64), np.asarray(reference, dtype=np.float64)
    rng = np.random.default_rng(seed)
    first = values[rng.integers(0, len(values), size=(draws, len(values)))].mean(axis=1)
    second = reference[rng.integers(0, len(reference), size=(draws, len(reference)))].mean(axis=1)
    low, high = np.percentile(first - second, [2.5, 97.5])
    return [float(low), float(high)]


def bootstrap_pair_interval(matrix: np.ndarray, *, draws: int = DRAWS, seed: int = SEED) -> list[float]:
    """Seed ARI: redraw the seeds, then average the pairs of distinct drawn seeds, so that pairs
    sharing a seed are not counted as independent evidence."""
    n = len(matrix)
    picks = np.random.default_rng(seed).integers(0, n, size=(draws, n))
    first, second = np.triu_indices(n, 1)
    left, right = picks[:, first], picks[:, second]
    distinct = left != right
    counts = distinct.sum(axis=1)
    means = np.where(counts > 0, (matrix[left, right] * distinct).sum(axis=1) / np.maximum(counts, 1), np.nan)
    low, high = np.nanpercentile(means, [2.5, 97.5])
    return [float(low), float(high)]


def clopper_pearson_upper(failures: int, runs: int) -> float:
    """Exact upper limit of the 95% interval for a share, given `failures` of `runs`."""
    from scipy.stats import beta

    return 1.0 if failures >= runs else float(beta.ppf(0.975, failures + 1, runs - failures))


def stats(values: list[float | None]) -> dict:
    """Mean, range and interval of one number over the seeds; a missing value makes the mean missing."""
    if any(value is None for value in values):
        return {"mean": None, "min": None, "median": None, "max": None, "interval": None,
                "missing": sum(value is None for value in values)}
    return {"mean": float(np.mean(values)), "min": float(min(values)), "median": float(np.median(values)),
            "max": float(max(values)), "interval": bootstrap_interval(values), "missing": 0}


def summarize_method(runs: list[dict], labelings: list[np.ndarray]) -> dict:
    matrix = ari_matrix(labelings)
    pairs = matrix[np.triu_indices(len(matrix), 1)]
    stories = sum(runs[0]["sizes_all"])
    sizes = np.array([run["sizes_all"] for run in runs], dtype=np.float64) / stories
    return {
        "seeds": [run["seed"] for run in runs], "runs": len(runs),
        "seed_ari": {"pairs": len(pairs), "mean": mean_pair_ari(matrix), "min": float(pairs.min()),
                     "max": float(pairs.max()), "interval": bootstrap_pair_interval(matrix),
                     "matrix": matrix.tolist()},
        **{key: stats([run[key] for run in runs]) for key in (
            "wcss_all", "wcss_train", "silhouette_all", "silhouette_train", "fit_seconds", "predict_seconds")},
        "empty_group_runs": sum(run["empty_group"] for run in runs),
        "group_share_mean": {"largest": float(sizes[:, 0].mean()), "smallest": float(sizes[:, -1].mean()),
                             "sorted": [float(x) for x in sizes.mean(axis=0)]},
        "run_details": runs,
    }


def verify_child(child: dict, *, snapshot: str, method: str, seed: int, purpose: str, inputs: dict,
                 directory: Path) -> None:
    expected = {"snapshot": snapshot, "method": method, "seed": seed, "purpose": purpose,
                "neural_sha256": inputs["neural_sha256"], "train_sha256": inputs["train_sha256"],
                "labels_sha256": digest(directory / "labels.npy"),
                "centers_sha256": digest(directory / "centers.npy")}
    for key, value in expected.items():
        if child.get(key) != value:
            raise RuntimeError(f"child {key} differs: {method} seed {seed} on {snapshot}")
    if child.get("code_changed_since_commit") is not False:
        raise RuntimeError(f"a child ran from uncommitted code: {method} seed {seed} on {snapshot}")


def aggregate(source: Path, snapshots: list[Path], *, rebuild_pair: tuple[str, str] = REBUILD_PAIR,
              expected_shared: int = EXPECTED_SHARED) -> dict:
    """Score every saved run. The same code serves the trial and a later rescore."""
    measured: dict | None = None
    report: dict = {}
    labels: dict[tuple[str, str, int], np.ndarray] = {}
    reproduction: dict = {}
    saved: dict[str, np.ndarray] = {}
    ids: dict[str, list[str]] = {}
    for snapshot in snapshots:
        vectors, train = load_inputs(snapshot)
        inputs = {"neural_sha256": digest(snapshot / "neural.npy"), "train_sha256": digest(snapshot / "train.npy"),
                  "documents_sha256": digest(snapshot / "documents.jsonl"),
                  "assignments_sha256": digest(snapshot / "assignments.npy")}
        pinned = DOCUMENT_SHA256.get(snapshot.name)
        if pinned is not None and inputs["documents_sha256"] != pinned:
            raise ValueError(f"{snapshot.name} is not the snapshot POC.0 recorded")
        ids[snapshot.name] = story_ids(snapshot)
        saved[snapshot.name] = np.load(snapshot / "assignments.npy", allow_pickle=False)
        if len(ids[snapshot.name]) != len(vectors) or saved[snapshot.name].shape != (len(vectors),):
            raise ValueError(f"{snapshot.name}: story IDs, vectors and saved groups need one row per story")
        samples = {"all": silhouette_positions(len(vectors)),
                   "train": np.flatnonzero(train)[silhouette_positions(int(train.sum()))]}
        methods = {}
        for method in METHODS:
            runs, labelings = [], []
            for seed in SEEDS:
                directory = source / "runs" / snapshot.name / f"{method}-s{seed}"
                child = read_json(directory / "result.json")
                verify_child(child, snapshot=snapshot.name, method=method, seed=seed, purpose="trial",
                             inputs=inputs, directory=directory)
                identity = {key: child[key] for key in SAME_IN_EVERY_RUN}
                if measured is None:
                    measured = identity
                elif identity != measured:
                    raise RuntimeError(f"code or library versions differ between runs: {method} seed {seed}")
                found = np.load(directory / "labels.npy", allow_pickle=False)
                labels[(snapshot.name, method, seed)] = found
                labelings.append(found)
                runs.append({"seed": seed, "fit_seconds": child["fit_seconds"],
                             "predict_seconds": child["predict_seconds"], "load_average_before": child["load_average_before"],
                             "labels_sha256": child["labels_sha256"], "centers_sha256": child["centers_sha256"],
                             "inertia": child["inertia"], "fit_stories": child["fit_stories"],
                             **run_metrics(vectors, train, found, np.load(directory / "centers.npy"), samples)})
            methods[method] = summarize_method(runs, labelings)
        for method in CANDIDATES:
            for key in ("wcss_all", "silhouette_all"):
                values = [run[key] for run in methods[method]["run_details"]]
                reference = [run[key] for run in methods[TODAY]["run_details"]]
                if None not in values and None not in reference:
                    methods[method][key]["difference_from_today"] = {
                        "mean": float(np.mean(values) - np.mean(reference)),
                        "interval": bootstrap_difference(values, reference)}
        directory = source / "reproduction" / snapshot.name
        child = read_json(directory / "result.json")
        verify_child(child, snapshot=snapshot.name, method=TODAY, seed=PRODUCTION_SEED,
                     purpose="reproduction", inputs=inputs, directory=directory)
        again = np.load(directory / "labels.npy", allow_pickle=False)
        reproduction[snapshot.name] = {
            "seed": PRODUCTION_SEED, "equals_saved_assignments": bool(np.array_equal(again, saved[snapshot.name])),
            "labels_sha256": child["labels_sha256"], "saved_assignments_sha256": inputs["assignments_sha256"]}
        report[snapshot.name] = {
            "articles": len(vectors), "train_articles": int(train.sum()), **inputs,
            "silhouette_samples": {name: {"stories": len(positions), "sha256": hashlib.sha256(
                positions.astype("<i8").tobytes()).hexdigest()} for name, positions in samples.items()},
            "methods": methods}
    result = {"seeds": list(SEEDS), "snapshots": report, "reproduction": reproduction,
              "rebuild": None, "measured": measured}
    if all(name in report for name in rebuild_pair):
        first, second = rebuild_pair
        where_first, where_second = shared_positions(ids[first], ids[second])
        pairs = {}
        for method in METHODS:
            rows = [{"seed": seed, **rebuild(labels[(first, method, seed)], labels[(second, method, seed)],
                                              where_first, where_second)} for seed in SEEDS]
            pairs[method] = {
                "pairs": rows,
                "ari": stats([row["ari"] for row in rows]),
                "share_changed": stats([row["share_changed"] for row in rows])}
        result["rebuild"] = {
            "snapshots": list(rebuild_pair), "shared_stories": len(where_first),
            "expected_shared_stories": expected_shared, "matches_expected": len(where_first) == expected_shared,
            "shared_ids_sha256": hashlib.sha256(json.dumps(sorted(
                ids[first][int(p)] for p in where_first)).encode()).hexdigest(),
            "methods": pairs,
            "today_saved_groups": rebuild(saved[first], saved[second], where_first, where_second)}
    result["bar"] = score_bar(result)
    return result


def at_least(value: float | None, bar: float) -> bool:
    return value is not None and value >= bar


def at_most(value: float | None, bar: float) -> bool:
    return value is not None and value <= bar


def score_bar(report: dict) -> dict:
    """Score the roadmap's POC.3 bar, with the rules the owner chose before the run: judge only the
    smallest n_init that reaches the seed-ARI bar everywhere, on 10-seed averages, on all stories.
    A missing number is never a pass, and larger n_init values are reported but never swapped in."""
    snapshots = report["snapshots"]
    rebuild_methods = (report.get("rebuild") or {}).get("methods", {})
    complete = len(snapshots) == len(SNAPSHOTS) and all(
        cell["seeds"] == list(SEEDS) and cell["runs"] == len(SEEDS)
        for snapshot in snapshots.values() for cell in snapshot["methods"].values())
    table = {}
    for method in CANDIDATES:
        cells = {name: snapshot["methods"] for name, snapshot in snapshots.items()}
        seed_ari = {name: cell[method]["seed_ari"]["mean"] for name, cell in cells.items()}
        wcss_means = {name: [cell[method]["wcss_all"]["mean"], cell[TODAY]["wcss_all"]["mean"]]
                      for name, cell in cells.items()}
        silhouette_means = {name: [cell[method]["silhouette_all"]["mean"], cell[TODAY]["silhouette_all"]["mean"]]
                            for name, cell in cells.items()}
        fit = {name: cell[method]["fit_seconds"]["max"] for name, cell in cells.items()}
        empty = sum(cell[method]["empty_group_runs"] for cell in cells.values())
        runs = sum(cell[method]["runs"] for cell in cells.values())
        rebuilt = rebuild_methods.get(method)
        rebuild_ari = rebuilt["ari"]["mean"] if rebuilt else None
        rebuild_changed = rebuilt["share_changed"]["mean"] if rebuilt else None
        table[method] = {
            "seed_ari": {"mean_per_snapshot": seed_ari, "bar": MIN_SEED_ARI,
                         "met": all(at_least(v, MIN_SEED_ARI) for v in seed_ari.values())},
            "wcss": {"method_and_today_means": wcss_means, "bar": "at most today's",
                     "met": all(m is not None and t is not None and m <= t for m, t in wcss_means.values())},
            "silhouette": {"method_and_today_means": silhouette_means,
                           "bar": f"at most {SILHOUETTE_MARGIN} below today's",
                           "met": all(m is not None and t is not None
                                      and round(t - m, 12) <= SILHOUETTE_MARGIN  # float noise must not flip an exact drop
                                      for m, t in silhouette_means.values())},
            "fit_seconds": {"slowest_per_snapshot": fit, "bar": MAX_FIT_SECONDS,
                            "met": all(at_most(v, MAX_FIT_SECONDS) for v in fit.values())},
            "no_empty_group": {"runs": runs, "runs_with_an_empty_group": empty,
                               "upper_limit_95": clopper_pearson_upper(empty, runs), "met": empty == 0},
            "rebuild_ari": {"mean": rebuild_ari, "bar": MIN_REBUILD_ARI, "met": at_least(rebuild_ari, MIN_REBUILD_ARI)},
            "rebuild_share_changed": {"mean": rebuild_changed, "bar": MAX_REBUILD_CHANGED,
                                      "met": at_most(rebuild_changed, MAX_REBUILD_CHANGED)},
        }
    judged = next((method for method in CANDIDATES if table[method]["seed_ari"]["met"]), None)
    failed = [] if judged is None else [name for name, check in table[judged].items() if not check["met"]]
    if not complete:
        failed.append("incomplete: every one of the three snapshots and methods needs all 10 seeds")
    met = judged is not None and not failed
    return {
        "verdict": "met" if met else "not met", "judged_setting": judged, "failed_bars": failed,
        "rules": {"judged": "strict", "seeds": "averages (slowest fit)", "rows": "all stories"},
        "no_setting_reaches_seed_ari": judged is None, "methods": table,
    }


def trial(snapshots: list[Path], output: Path, *, spawn: Callable[..., None] = run_child,
          rebuild_pair: tuple[str, str] = REBUILD_PAIR, expected_shared: int = EXPECTED_SHARED) -> dict:
    """Every fit of every method, seed and snapshot in its own process, then one scoring pass."""
    ensure_clean()
    output = output_directory(output)
    output.mkdir(parents=True)
    order = list(METHODS)
    for index, seed in enumerate(SEEDS):
        turn = index % len(order)  # rotate the method order so none always runs first
        for snapshot in snapshots:
            for method in order[turn:] + order[:turn]:
                spawn(snapshot, output / "runs" / snapshot.name / f"{method}-s{seed}", method, seed, "trial")
                print(f"completed {snapshot.name} {method} seed {seed}", flush=True)
    for snapshot in snapshots:
        spawn(snapshot, output / "reproduction" / snapshot.name, TODAY, PRODUCTION_SEED, "reproduction")
        print(f"completed {snapshot.name} reproduction", flush=True)
    result = aggregate(output, snapshots, rebuild_pair=rebuild_pair, expected_shared=expected_shared)
    if {key: STARTUP[key] for key in SAME_IN_EVERY_RUN} != result["measured"]:
        raise RuntimeError("the runs did not come from this process's code")
    result = {**result, "limits": LIMITS, "snapshot_paths": [str(snapshot) for snapshot in snapshots], **STARTUP}
    write_json(output / "result.json", result)
    return result


def rescore(source: Path, snapshots: list[Path], output: Path, *, rebuild_pair: tuple[str, str] = REBUILD_PAIR,
            expected_shared: int = EXPECTED_SHARED) -> dict:
    """Score the saved runs of a trial again, without running any fit."""
    output = output_directory(output)
    saved = read_json(source / "result.json")
    result = aggregate(source, snapshots, rebuild_pair=rebuild_pair, expected_shared=expected_shared)
    output.mkdir(parents=True)
    result = {**result, "limits": LIMITS, "source_result_sha256": digest(source / "result.json"),
              "source_commit": saved["commit"], **STARTUP}
    write_json(output / "result.json", result)
    return result


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawTextHelpFormatter)
    parser.add_argument("command", choices=("trial", "run", "rescore"))
    parser.add_argument("snapshots", nargs="+", type=Path)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--source", type=Path)
    parser.add_argument("--method", choices=tuple(METHODS))
    parser.add_argument("--seed", type=int)
    parser.add_argument("--purpose", choices=("trial", "reproduction"), default="trial")
    args = parser.parse_args()
    require_no_env_file()
    if args.command == "run":
        if len(args.snapshots) != 1 or args.method is None or args.seed is None:
            parser.error("run needs one snapshot, --method and --seed")
        one_run(args.snapshots[0], args.output, args.method, args.seed, purpose=args.purpose)
        return
    if sorted(snapshot.name for snapshot in args.snapshots) != sorted(SNAPSHOTS):
        parser.error(f"{args.command} needs exactly the snapshots {', '.join(SNAPSHOTS)}")
    if args.command == "rescore":
        if args.source is None:
            parser.error("rescore needs --source (a trial folder)")
        result = rescore(args.source, args.snapshots, args.output)
    else:
        result = trial(args.snapshots, args.output)
    print(json.dumps(result["bar"], indent=2))


if __name__ == "__main__":
    main()
