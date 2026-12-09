"""POC.3 uses made-up vectors only; the trial on the real snapshots is run separately."""

from __future__ import annotations

import importlib.util
import inspect
import itertools
import json
import sys
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pytest
from sklearn.cluster import KMeans, MiniBatchKMeans
from sklearn.metrics import adjusted_rand_score

import newsrec.data
import newsrec.model
from newsrec.data import digest, read_json, write_json

spec = importlib.util.spec_from_file_location(
    "poc3_clusters", Path(__file__).parents[2] / "poc/poc3_clusters.py"
)
assert spec is not None and spec.loader is not None
poc3 = importlib.util.module_from_spec(spec)
spec.loader.exec_module(poc3)

COMMIT = "abcdef0123456789"
ENSURE_CLEAN = poc3.ensure_clean


def blobs(count: int = 320, dim: int = 6, seed: int = 0) -> np.ndarray:
    rng = np.random.default_rng(seed)
    centres = rng.normal(size=(poc3.GROUPS, dim)) * 6
    groups = rng.integers(0, poc3.GROUPS, size=count)
    return (centres[groups] + rng.normal(scale=0.3, size=(count, dim))).astype(np.float32)


def snapshot(root: Path, name: str, vectors: np.ndarray, ids: list[str] | None = None) -> Path:
    directory = root / name
    directory.mkdir(parents=True)
    train = np.arange(len(vectors)) < int(len(vectors) * 0.8)
    ids = ids or [f"{name}-{n}" for n in range(len(vectors))]
    np.save(directory / "neural.npy", vectors)
    np.save(directory / "train.npy", train)
    (directory / "documents.jsonl").write_text(
        "".join(json.dumps({"id": story, "text": "Made-up fiction."}) + "\n" for story in ids), encoding="utf-8")
    write_json(directory / "manifest.json",
               {"documents_sha256": digest(directory / "documents.jsonl"), "articles": len(ids)})
    saved = MiniBatchKMeans(n_clusters=8, random_state=poc3.PRODUCTION_SEED, n_init=5,
                            batch_size=512).fit(vectors[train]).predict(vectors)
    np.save(directory / "assignments.npy", saved)
    return directory


@pytest.fixture
def private(monkeypatch, tmp_path):
    """Point the module at a private folder named like a measured commit; nothing real is touched."""
    monkeypatch.setattr(poc3, "OUTPUT_ROOT", tmp_path / "artifacts")
    monkeypatch.setitem(poc3.STARTUP, "commit", COMMIT)
    monkeypatch.setitem(poc3.STARTUP, "code_changed_since_commit", False)
    monkeypatch.setattr(poc3, "ensure_clean", lambda: None)
    return tmp_path / "artifacts" / COMMIT[:7]


def in_process(snapshot_path, output, method, seed, purpose):
    poc3.one_run(snapshot_path, output, method, seed, purpose=purpose)


def snapshots(tmp_path: Path) -> list[Path]:
    """Two builds that share 220 stories, in different orders and positions, and one unrelated build."""
    base = blobs(300, seed=1)
    return [
        snapshot(tmp_path, "snap-a", blobs(seed=2)),
        snapshot(tmp_path, "snap-b", base[:260], [f"story-{n}" for n in range(260)]),
        snapshot(tmp_path, "snap-c", base[40:300], [f"story-{n}" for n in range(40, 300)]),
    ]


def small_trial(tmp_path, private, monkeypatch, *, seeds=3):
    monkeypatch.setattr(poc3, "SEEDS", poc3.SEEDS[:seeds])
    paths = snapshots(tmp_path)
    result = poc3.trial(paths, private, spawn=in_process, rebuild_pair=("snap-b", "snap-c"), expected_shared=220)
    return paths, result


def test_seeds_are_development_seeds_and_today_is_the_production_call():
    assert poc3.SEEDS == tuple(range(20261207, 20261217))
    assert poc3.PRODUCTION_SEED == 20260823 and poc3.PRODUCTION_SEED not in poc3.SEEDS
    source = " ".join(inspect.getsource(newsrec.model.train).split())
    assert ("MiniBatchKMeans( n_clusters=8, random_state=SEED, n_init=5, batch_size=512 )"
            ".fit(vectors[train_mask])") in source
    today = poc3.make_model(poc3.TODAY, 7)
    assert isinstance(today, MiniBatchKMeans)
    assert {key: today.get_params()[key] for key in ("n_clusters", "random_state", "n_init", "batch_size")} == {
        "n_clusters": 8, "random_state": 7, "n_init": 5, "batch_size": 512}
    for method, n_init in (("kmeans-10", 10), ("kmeans-25", 25), ("kmeans-50", 50)):
        new = poc3.make_model(method, 7)
        assert isinstance(new, KMeans) and (new.n_clusters, new.n_init, new.random_state) == (8, n_init, 7)
    vectors = blobs()
    train = np.arange(len(vectors)) < 250
    direct = MiniBatchKMeans(n_clusters=8, random_state=7, n_init=5, batch_size=512).fit(vectors[train])
    assert np.array_equal(poc3.make_model(poc3.TODAY, 7).fit(vectors[train]).predict(vectors),
                          direct.predict(vectors))


def test_matching_pairs_groups_before_counting_changes():
    first = np.repeat([0, 1, 2], 4)
    renamed = np.repeat([2, 0, 1], 4)
    assert (first != renamed).all()  # group numbers alone would say every story changed
    assert poc3.match_groups(first, renamed)["changed"] == 0
    moved = renamed.copy()
    moved[0], moved[5] = 0, 1  # two stories leave their group
    result = poc3.match_groups(first, moved)
    assert (result["changed"], result["matched"]) == (2, 10)
    assert result["share_changed"] == pytest.approx(2 / 12)
    merged = np.repeat([0, 0, 1], 4)  # fewer groups on one side
    assert poc3.match_groups(first, merged)["changed"] == poc3.match_groups(merged, first)["changed"] == 4
    with pytest.raises(ValueError):
        poc3.match_groups(first, first[:-1])


def test_rebuild_compares_only_shared_stories_in_the_first_builds_order():
    where_first, where_second = poc3.shared_positions(["a", "b", "c", "d"], ["z", "c", "b", "y", "a"])
    assert list(where_first) == [0, 1, 2] and list(where_second) == [4, 2, 1]
    first = np.array([0, 0, 1, 1])
    second = np.array([9, 3, 7, 9, 7])  # shared stories a, b, c carry 7, 7, 3: the same groups renamed
    same = poc3.rebuild(first, second, where_first, where_second)
    assert (same["ari"], same["changed"], same["stories"]) == (1.0, 0, 3)
    second[2] = 3  # story b joins story c's group
    assert poc3.rebuild(first, second, where_first, where_second)["changed"] == 1
    with pytest.raises(ValueError, match="duplicate"):
        poc3.shared_positions(["a", "a"], ["a"])


def test_seed_agreement_is_the_mean_over_all_pairs_of_seeds():
    rng = np.random.default_rng(3)
    labelings = [rng.integers(0, 4, size=60) for _ in range(10)]
    matrix = poc3.ari_matrix(labelings)
    assert len(matrix[np.triu_indices(10, 1)]) == 45
    expected = np.mean([adjusted_rand_score(a, b) for a, b in itertools.combinations(labelings, 2)])
    assert poc3.mean_pair_ari(matrix) == pytest.approx(expected)
    assert poc3.mean_pair_ari(poc3.ari_matrix([labelings[0]] * 10)) == 1


def test_intervals_are_repeatable_and_do_not_count_a_seed_against_itself():
    values = [1.0, 2.0, 3.0, 4.0, 5.0, 6.0, 7.0, 8.0, 9.0, 10.0]
    low, high = poc3.bootstrap_interval(values)
    assert [low, high] == poc3.bootstrap_interval(values) and low < np.mean(values) < high
    assert poc3.bootstrap_interval([2.0] * 10) == [2.0, 2.0]
    assert poc3.bootstrap_difference([3.0] * 10, [1.0] * 10) == [2.0, 2.0]
    matrix = np.full((10, 10), 0.5)
    np.fill_diagonal(matrix, 1.0)
    assert poc3.bootstrap_pair_interval(matrix) == [0.5, 0.5]  # same-seed pairs (ARI 1) are left out
    assert poc3.clopper_pearson_upper(0, 50) == pytest.approx(0.0711, abs=5e-5)  # the roadmap's figure
    assert poc3.clopper_pearson_upper(0, 30) == pytest.approx(1 - 0.025 ** (1 / 30))
    assert poc3.clopper_pearson_upper(30, 30) == 1.0


def test_wcss_is_the_models_own_inertia_and_the_sum_of_squared_distances():
    vectors = blobs()
    model = KMeans(n_clusters=8, n_init=3, random_state=1).fit(vectors.astype(np.float64))
    labels = model.predict(vectors.astype(np.float64))
    assert poc3.wcss(vectors.astype(np.float64), labels, model.cluster_centers_) == pytest.approx(
        model.inertia_, rel=1e-9)
    half = np.arange(len(vectors)) < 100
    assert poc3.wcss(vectors, labels, model.cluster_centers_, np.flatnonzero(half)) < poc3.wcss(
        vectors, labels, model.cluster_centers_)
    assert poc3.wcss(np.array([[0, 0], [2, 0]], dtype=np.float32), np.array([0, 0]),
                     np.array([[1, 0]], dtype=np.float32)) == 2.0


def test_silhouette_stories_are_fixed_and_shared_by_every_method():
    first = poc3.silhouette_positions(30_000)
    assert np.array_equal(first, poc3.silhouette_positions(30_000))
    assert len(first) == len(set(first)) == 6000 and (np.diff(first) > 0).all() and first[-1] < 30_000
    assert not np.array_equal(first, poc3.silhouette_positions(30_001))
    assert len(poc3.silhouette_positions(100)) == 100  # a small snapshot uses every story
    vectors = blobs()
    positions = poc3.silhouette_positions(len(vectors), 100)
    good = poc3.make_model("kmeans-10", 1).fit(vectors).predict(vectors)
    assert poc3.silhouette(vectors, good, positions) > 0.5
    assert poc3.silhouette(vectors, np.zeros(len(vectors), dtype=int), positions) is None  # one group


def test_empty_groups_are_found_among_training_stories_and_among_all_stories():
    vectors, train = blobs(80), np.arange(80) < 60
    samples = {"all": np.arange(80), "train": np.arange(60)}
    centers = np.zeros((8, 6), dtype=np.float32)
    full = np.arange(80) % 8
    assert not poc3.run_metrics(vectors, train, full, centers, samples)["empty_group"]
    assert poc3.run_metrics(vectors, train, np.where(full == 7, 6, full), centers, samples)["empty_group"]
    late = np.where(train & (full == 7), 6, full)  # group 7 holds only held-out stories
    metrics = poc3.run_metrics(vectors, train, late, centers, samples)
    assert metrics["empty_group"] and 0 in metrics["sizes_train"] and 0 not in metrics["sizes_all"]
    assert metrics["sizes_all"] == sorted(metrics["sizes_all"], reverse=True)
    with pytest.raises(ValueError, match="eight groups"):
        poc3.run_metrics(vectors, train, full + 1, centers, samples)


def test_fit_time_covers_the_fit_call_only_and_fits_the_training_rows(private, tmp_path, monkeypatch):
    clock = SimpleNamespace(now=100.0)
    seen = {}

    class Model:
        cluster_centers_ = np.zeros((8, 6), dtype=np.float32)
        inertia_ = 0.0

        def fit(self, rows):
            clock.now += 5.0
            seen["fit_rows"] = len(rows)

        def predict(self, rows):
            clock.now += 2.0
            seen["predict_rows"] = len(rows)
            return np.zeros(len(rows), dtype=np.int32)

        def get_params(self):
            return {}

    monkeypatch.setattr(poc3, "time", SimpleNamespace(perf_counter=lambda: clock.now))
    monkeypatch.setattr(poc3, "make_model", lambda *_: Model())
    path = snapshot(tmp_path, "snap-a", blobs())
    result = poc3.one_run(path, private / "run", poc3.TODAY, poc3.SEEDS[0])
    assert (result["fit_seconds"], result["predict_seconds"]) == (5.0, 2.0)
    assert (seen["fit_rows"], seen["predict_rows"], result["fit_stories"]) == (256, 320, 256)


def test_old_and_new_read_the_same_saved_inputs(private, tmp_path):
    path = snapshot(tmp_path, "snap-a", blobs())
    old = poc3.one_run(path, private / "old", poc3.TODAY, poc3.SEEDS[0])
    new = poc3.one_run(path, private / "new", "kmeans-10", poc3.SEEDS[0], purpose="reproduction")
    for key in ("neural_sha256", "train_sha256", "fit_stories", "articles", "threads", "commit"):
        assert old[key] == new[key]
    assert old["neural_sha256"] == digest(path / "neural.npy") and old["threads"] == 4
    recorded = [pool["num_threads"] for pool in old["thread_pools"] + new["thread_pools"]]
    assert all(count <= 4 for count in recorded)
    unlimited = max((pool["num_threads"] for pool in poc3.threadpool_info()), default=0)
    if unlimited > 4:  # on a machine with more cores the limit must really have been applied
        assert max(recorded) <= 4 < unlimited
    assert old["parameters"]["n_init"] == 5 and new["parameters"]["n_init"] == 10
    assert (new["purpose"], new["seed"]) == ("reproduction", poc3.SEEDS[0])
    with pytest.raises(FileExistsError):
        poc3.one_run(path, private / "old", poc3.TODAY, poc3.SEEDS[0])
    bad = tmp_path / "bad"
    bad.mkdir()
    np.save(bad / "neural.npy", blobs().astype(np.float64))
    np.save(bad / "train.npy", np.ones(320, dtype=bool))
    with pytest.raises(ValueError, match="unexpected saved vectors"):
        poc3.load_inputs(bad)


def passing_cell(**changes):
    cell = {"seeds": list(poc3.SEEDS), "runs": len(poc3.SEEDS), "seed_ari": {"mean": 0.9},
            "wcss_all": {"mean": 99.0}, "silhouette_all": {"mean": 0.5}, "fit_seconds": {"max": 1.0},
            "empty_group_runs": 0}
    return {**cell, **changes}


def passing_report():
    snapshots_ = {name: {"methods": {
        poc3.TODAY: passing_cell(seed_ari={"mean": 0.4}, wcss_all={"mean": 100.0}, fit_seconds={"max": 0.1}),
        **{method: passing_cell() for method in poc3.CANDIDATES}}} for name in ("a", "b", "c")}
    rebuild = {"methods": {method: {"ari": {"mean": 0.9}, "share_changed": {"mean": 0.05}}
                           for method in poc3.CANDIDATES}}
    return {"snapshots": snapshots_, "rebuild": rebuild}


def edit(report, method, snapshot_name, **changes):
    cell = report["snapshots"][snapshot_name]["methods"][method]
    cell.update(changes)
    return report


def test_the_bar_is_met_only_when_every_part_passes_at_the_edges():
    result = poc3.score_bar(passing_report())
    assert (result["verdict"], result["judged_setting"], result["failed_bars"]) == ("met", "kmeans-10", [])
    edge = passing_report()  # every number exactly on its bar; 0.5 - 0.498 is 0.0020000000000000018 in floats
    for name in ("a", "b", "c"):
        edit(edge, "kmeans-10", name, seed_ari={"mean": 0.80}, wcss_all={"mean": 100.0},
             silhouette_all={"mean": 0.498}, fit_seconds={"max": 5.0})
        edge["snapshots"][name]["methods"][poc3.TODAY]["silhouette_all"] = {"mean": 0.5}
    edge["rebuild"]["methods"]["kmeans-10"] = {"ari": {"mean": 0.80}, "share_changed": {"mean": 0.10}}
    assert poc3.score_bar(edge)["verdict"] == "met"


@pytest.mark.parametrize("name, change, failed", [
    ("wcss", {"wcss_all": {"mean": 100.01}}, "wcss"),
    ("silhouette", {"silhouette_all": {"mean": 0.4979}}, "silhouette"),
    ("fit time", {"fit_seconds": {"max": 5.01}}, "fit_seconds"),
    ("empty group", {"empty_group_runs": 1}, "no_empty_group"),
    ("missing silhouette", {"silhouette_all": {"mean": None}}, "silhouette"),
    ("missing wcss", {"wcss_all": {"mean": None}}, "wcss"),
])
def test_one_failing_bar_makes_the_judged_setting_not_met(name, change, failed):
    report = edit(passing_report(), "kmeans-10", "b", **change)
    result = poc3.score_bar(report)
    # kmeans-25 would pass everything, but the owner chose strict: it is never swapped in.
    assert result["verdict"] == "not met" and result["judged_setting"] == "kmeans-10", name
    assert result["failed_bars"] == [failed]
    assert result["methods"]["kmeans-25"]["wcss"]["met"] and result["methods"]["kmeans-25"]["seed_ari"]["met"]


@pytest.mark.parametrize("rebuild, failed", [
    ({"ari": {"mean": 0.7999}, "share_changed": {"mean": 0.05}}, "rebuild_ari"),
    ({"ari": {"mean": 0.9}, "share_changed": {"mean": 0.1001}}, "rebuild_share_changed"),
    ({"ari": {"mean": None}, "share_changed": {"mean": 0.05}}, "rebuild_ari"),
])
def test_rebuild_bars_use_the_ten_pair_mean(rebuild, failed):
    report = passing_report()
    report["rebuild"]["methods"]["kmeans-10"] = rebuild
    result = poc3.score_bar(report)
    assert result["verdict"] == "not met" and result["failed_bars"] == [failed]
    report["rebuild"] = None  # no rebuild comparison: missing evidence is not a pass
    assert poc3.score_bar(report)["failed_bars"] == ["rebuild_ari", "rebuild_share_changed"]


def test_the_smallest_setting_reaching_the_seed_bar_everywhere_is_judged():
    report = edit(passing_report(), "kmeans-10", "c", seed_ari={"mean": 0.7999})
    result = poc3.score_bar(report)
    assert (result["verdict"], result["judged_setting"]) == ("met", "kmeans-25")
    for method in ("kmeans-25", "kmeans-50"):
        edit(report, method, "a", seed_ari={"mean": 0.79})
    result = poc3.score_bar(report)
    assert (result["verdict"], result["judged_setting"], result["no_setting_reaches_seed_ari"]) == (
        "not met", None, True)
    incomplete = passing_report()
    edit(incomplete, "kmeans-10", "a", seeds=list(poc3.SEEDS[:9]), runs=9)
    assert poc3.score_bar(incomplete)["verdict"] == "not met"


def test_a_verdict_needs_all_three_snapshots():
    report = passing_report()
    for kept in (0, 1, 2):
        short = {**report, "snapshots": dict(list(report["snapshots"].items())[:kept])}
        result = poc3.score_bar(short)
        assert result["verdict"] == "not met", kept
        assert any(item.startswith("incomplete") for item in result["failed_bars"]), kept


def test_trial_runs_every_fit_in_turn_and_scores_without_touching_the_database(private, tmp_path, monkeypatch):
    def forbidden(*_args, **_kwargs):
        raise AssertionError("the database or its settings were used")

    for target, name in ((poc3.harness, "MongoClient"), (poc3.harness, "settings"), (newsrec.data, "settings")):
        monkeypatch.setattr(target, name, forbidden)
    order = []

    def record(snapshot_path, output, method, seed, purpose):
        order.append((snapshot_path.name, method, seed, purpose))
        poc3.one_run(snapshot_path, output, method, seed, purpose=purpose)

    monkeypatch.setattr(poc3, "SEEDS", poc3.SEEDS[:3])
    paths = snapshots(tmp_path)
    before = {p: p.stat().st_mtime_ns for path in paths for p in path.iterdir()}
    result = poc3.trial(paths, private, spawn=record, rebuild_pair=("snap-b", "snap-c"), expected_shared=220)
    assert {p: p.stat().st_mtime_ns for path in paths for p in path.iterdir()} == before
    assert sorted(p.name for p in (tmp_path / "artifacts").iterdir()) == [COMMIT[:7]]
    assert len(order) == 3 * 4 * 3 + 3 and [o[3] for o in order].count("reproduction") == 3
    blocks = [order[n * 12:(n + 1) * 12] for n in range(3)]  # one block per seed: 3 snapshots x 4 methods
    for block in blocks:
        for start in range(0, 12, 4):
            assert sorted(entry[1] for entry in block[start:start + 4]) == sorted(poc3.METHODS)
    assert len({block[0][1] for block in blocks}) == 3  # the method that goes first changes with the seed
    assert all(check["equals_saved_assignments"] for check in result["reproduction"].values())
    assert result["rebuild"]["shared_stories"] == 220 and result["rebuild"]["matches_expected"]
    today = result["rebuild"]["today_saved_groups"]
    assert today["stories"] == 220 and 0 <= today["share_changed"] <= 1
    summary = result["snapshots"]["snap-b"]["methods"]["kmeans-10"]
    assert summary["seed_ari"]["pairs"] == 3 and summary["runs"] == 3 and len(summary["run_details"]) == 3
    difference = summary["wcss_all"]["difference_from_today"]
    reference = result["snapshots"]["snap-b"]["methods"][poc3.TODAY]["wcss_all"]["mean"]
    assert difference["mean"] == pytest.approx(summary["wcss_all"]["mean"] - reference)
    assert difference["interval"][0] <= difference["interval"][1]
    assert result["bar"]["verdict"] == "met" and result["bar"]["judged_setting"] == "kmeans-10"
    assert read_json(private / "result.json")["bar"] == result["bar"]
    assert result["measured"]["commit"] == COMMIT and result["limits"]


def test_a_saved_trial_can_be_scored_again_and_a_changed_run_is_refused(private, tmp_path, monkeypatch):
    paths, result = small_trial(tmp_path, private, monkeypatch, seeds=2)
    again = poc3.rescore(private, paths, private / "rescored", rebuild_pair=("snap-b", "snap-c"), expected_shared=220)
    assert again["snapshots"] == result["snapshots"] and again["bar"] == result["bar"]
    assert again["source_commit"] == COMMIT and again["source_result_sha256"] == digest(private / "result.json")
    with pytest.raises(FileExistsError):
        poc3.rescore(private, paths, private / "rescored")
    seed = poc3.SEEDS[0]
    child = private / f"runs/snap-b/kmeans-10-s{seed}"
    original = read_json(child / "result.json")
    kwargs = {"rebuild_pair": ("snap-b", "snap-c"), "expected_shared": 220}
    write_json(child / "result.json", {**original, "commit": "f" * 40})
    with pytest.raises(RuntimeError, match="differ between runs"):
        poc3.aggregate(private, paths, **kwargs)
    write_json(child / "result.json", {**original, "code_changed_since_commit": True})
    with pytest.raises(RuntimeError, match="uncommitted"):
        poc3.aggregate(private, paths, **kwargs)
    write_json(child / "result.json", original)
    saved = np.load(child / "labels.npy")
    np.save(child / "labels.npy", np.zeros_like(saved))
    with pytest.raises(RuntimeError, match="labels_sha256 differs"):
        poc3.aggregate(private, paths, **kwargs)
    np.save(child / "labels.npy", saved)
    np.save(paths[1] / "neural.npy", np.load(paths[1] / "neural.npy") + 1)
    with pytest.raises(RuntimeError, match="neural_sha256 differs"):
        poc3.aggregate(private, paths, **kwargs)


def test_a_reproduction_that_differs_is_reported_and_decides_nothing(private, tmp_path, monkeypatch):
    paths, result = small_trial(tmp_path, private, monkeypatch, seeds=2)
    np.save(paths[0] / "assignments.npy", (np.load(paths[0] / "assignments.npy") + 1) % 8)
    again = poc3.aggregate(private, paths, rebuild_pair=("snap-b", "snap-c"), expected_shared=220)
    assert not again["reproduction"]["snap-a"]["equals_saved_assignments"]
    assert again["reproduction"]["snap-b"]["equals_saved_assignments"]
    assert again["bar"] == result["bar"]  # the owner allowed this check for reproduction only


def test_story_ids_vectors_and_saved_groups_must_line_up(tmp_path):
    short = snapshot(tmp_path, "snap-a", blobs(), [f"s{n}" for n in range(319)])  # one ID too few
    with pytest.raises(ValueError, match="one row per story"):
        poc3.aggregate(tmp_path / "no-runs", [short])
    other = snapshot(tmp_path, "snap-b", blobs())
    np.save(other / "assignments.npy", np.zeros(10, dtype=np.int32))  # saved groups for too few stories
    with pytest.raises(ValueError, match="one row per story"):
        poc3.aggregate(tmp_path / "no-runs", [other])


def test_each_fit_is_a_new_python_process_with_the_env_file_forced_away(private, tmp_path, monkeypatch):
    seen = {}

    def fake_run(command, **kwargs):
        seen.update(command=command, **kwargs)
        return SimpleNamespace(returncode=0, stderr="")

    monkeypatch.setattr(poc3, "subprocess", SimpleNamespace(run=fake_run))
    monkeypatch.setenv("NEWS_ENV_FILE", str(tmp_path / "parent-value.env"))  # the child must not inherit it
    poc3.run_child(tmp_path / "snap-a", private / "runs/a", "kmeans-10", poc3.SEEDS[0], "trial")
    command = seen["command"]
    assert command[:3] == [sys.executable, str(poc3.HERE), "run"]
    assert command[command.index("--method") + 1] == "kmeans-10"
    assert command[command.index("--seed") + 1] == str(poc3.SEEDS[0])
    assert seen["env"]["NEWS_ENV_FILE"] == "/nonexistent/x.env" and not seen.get("shell")
    monkeypatch.setattr(poc3, "subprocess", SimpleNamespace(
        run=lambda *_a, **_k: SimpleNamespace(returncode=1, stderr="boom")))
    with pytest.raises(RuntimeError, match="child failed"):
        poc3.run_child(tmp_path / "snap-a", private / "runs/b", "kmeans-10", poc3.SEEDS[0], "trial")
    assert (private / "runs/b.stderr.txt").read_text(encoding="utf-8") == "boom"


def test_a_failed_child_leaves_no_log_outside_the_private_folder(tmp_path):
    with pytest.raises(RuntimeError, match="no log was written"):
        poc3.run_child(tmp_path / "missing-snapshot", tmp_path / "outside", "kmeans-10", poc3.SEEDS[0], "trial")
    assert not (tmp_path / "outside.stderr.txt").exists() and not (tmp_path / "outside").exists()


def test_a_failed_child_keeps_its_log_inside_the_private_folder(private, tmp_path, monkeypatch):
    monkeypatch.setattr(poc3, "subprocess", SimpleNamespace(
        run=lambda *_a, **_k: SimpleNamespace(returncode=1, stderr="the child's error")))
    (private / "runs").mkdir(parents=True)
    (private / "runs/taken.stderr.txt").write_text("earlier log", encoding="utf-8")
    with pytest.raises(RuntimeError, match="no log was written"):  # an existing log is never overwritten
        poc3.run_child(tmp_path / "snap-a", private / "runs/taken", "kmeans-10", poc3.SEEDS[0], "trial")
    assert (private / "runs/taken.stderr.txt").read_text(encoding="utf-8") == "earlier log"
    with pytest.raises(RuntimeError, match="details in"):
        poc3.run_child(tmp_path / "snap-a", private / "runs/new", "kmeans-10", poc3.SEEDS[0], "trial")
    assert (private / "runs/new.stderr.txt").read_text(encoding="utf-8") == "the child's error"


def test_trial_stops_before_any_output_when_the_code_is_not_committed(monkeypatch, tmp_path):
    monkeypatch.setattr(poc3, "OUTPUT_ROOT", tmp_path / "artifacts")
    monkeypatch.setitem(poc3.STARTUP, "commit", COMMIT)
    monkeypatch.setitem(poc3.STARTUP, "code_changed_since_commit", True)
    calls = []
    with pytest.raises(RuntimeError, match="commit the code"):
        poc3.trial([], tmp_path / "artifacts" / COMMIT[:7], spawn=lambda *args: calls.append(args))
    assert calls == [] and not (tmp_path / "artifacts").exists()


def test_a_recorded_snapshot_name_must_hold_the_recorded_content(tmp_path):
    fake = snapshot(tmp_path, poc3.SNAPSHOTS[1], blobs())
    with pytest.raises(ValueError, match="not the snapshot POC.0 recorded"):
        poc3.aggregate(tmp_path / "no-runs", [fake])


def test_output_guard_needs_a_new_folder_inside_the_commit_folder(private, tmp_path):
    root = tmp_path / "artifacts"
    root.mkdir()
    (root / "escape").symlink_to(tmp_path, target_is_directory=True)
    (private / "taken").mkdir(parents=True)
    for path, error in ((root, ValueError), (tmp_path / "outside", ValueError), (root / "escape/leak", ValueError),
                        (root / "1234567/run", ValueError), (root / "abcdef", ValueError),
                        (private / "taken", FileExistsError)):
        with pytest.raises(error):
            poc3.output_directory(path)
    assert poc3.output_directory(private / "runs/a") == (private / "runs/a").resolve()


def test_a_trial_needs_committed_code_a_clean_tree_and_no_env_file(monkeypatch, tmp_path):
    monkeypatch.setitem(poc3.STARTUP, "code_changed_since_commit", True)
    with pytest.raises(RuntimeError, match="commit the code"):
        ENSURE_CLEAN()
    monkeypatch.setitem(poc3.STARTUP, "code_changed_since_commit", False)
    monkeypatch.setattr(poc3.harness, "_git", lambda *_: " M ml/poc/other.py")
    with pytest.raises(RuntimeError, match="clean worktree"):
        ENSURE_CLEAN()
    monkeypatch.setattr(poc3.harness, "_git", lambda *_: "")
    ENSURE_CLEAN()
    monkeypatch.delenv("NEWS_ENV_FILE", raising=False)
    with pytest.raises(SystemExit):
        poc3.require_no_env_file()
    existing = tmp_path / "real.env"
    existing.write_text("", encoding="utf-8")
    monkeypatch.setenv("NEWS_ENV_FILE", str(existing))
    with pytest.raises(SystemExit):
        poc3.require_no_env_file()
    monkeypatch.setenv("NEWS_ENV_FILE", str(tmp_path / "missing.env"))
    poc3.require_no_env_file()


def test_command_line_runs_one_fit_and_refuses_other_snapshots(private, tmp_path, monkeypatch):
    monkeypatch.setenv("NEWS_ENV_FILE", str(tmp_path / "missing.env"))
    path = snapshot(tmp_path, "snap-a", blobs())
    monkeypatch.setattr(sys, "argv", ["poc3", "run", str(path), "--output", str(private / "one"),
                                      "--method", "kmeans-10", "--seed", str(poc3.SEEDS[0])])
    poc3.main()
    assert read_json(private / "one/result.json")["method"] == "kmeans-10"
    monkeypatch.setattr(sys, "argv", ["poc3", "trial", str(path), "--output", str(private / "two")])
    with pytest.raises(SystemExit):
        poc3.main()
    assert not (private / "two").exists()
