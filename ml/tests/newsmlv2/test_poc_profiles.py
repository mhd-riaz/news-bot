"""POC.4 tests use made-up labels, stories and vectors; never the real corpus or database."""

from __future__ import annotations

import importlib.util
import json
import socket
from pathlib import Path

import numpy as np
import pytest

from newsrec.data import read_json
from newsrec.index import Index

spec = importlib.util.spec_from_file_location("poc4_profiles", Path(__file__).parents[2] / "poc/poc4_profiles.py")
assert spec is not None and spec.loader is not None
poc4 = importlib.util.module_from_spec(spec)
spec.loader.exec_module(poc4)


@pytest.fixture
def private(tmp_path, monkeypatch):
    monkeypatch.setenv("NEWS_ENV_FILE", "/nonexistent/x.env")
    monkeypatch.setattr(poc4, "OUTPUT_ROOT", tmp_path / "outputs")
    monkeypatch.setitem(poc4.STARTUP, "commit", "abcdef0123456789")
    monkeypatch.setattr(poc4, "ensure_clean", lambda: None)
    return tmp_path / "outputs/abcdef0"


def test_training_topics_never_access_test_topics():
    class Sealed(dict):
        def __getitem__(self, key):
            if key == "topic":
                raise AssertionError("a test topic was accessed")
            return super().__getitem__(key)
    rows = [{"article_id": "made-up", "aliases": ["older"], "split": "train", "topic": "one"},
            Sealed(article_id="sealed", split="test")]
    assert poc4.training_topics(rows) == {"made-up": "one", "older": "one"}


def test_pool_deduplicates_aliases_and_excludes_protected_groups_and_features(index):
    rows = [{"article_id": "article-0", "aliases": ["article-1"], "split": "train", "topic": "one"},
            {"article_id": "sealed-outside", "aliases": ["article-2"], "split": "test"},
            {"article_id": "old-3", "aliases": ["article-3"], "split": "train", "topic": "two"},
            {"article_id": "article-4", "split": "train", "topic": "two"},
            {"article_id": "article-6", "split": "train", "topic": "three"},
            {"article_id": "article-7", "split": "train", "topic": "four"}]
    index.groups[0] = index.groups[2]
    index.has_features[4] = False
    index.matrices["svd"] = np.array(index.matrices["svd"])
    index.matrices["svd"][6] = 0
    index.matrices["neural"] = np.array(index.matrices["neural"])
    index.matrices["neural"][7] = 0
    pool, excluded = poc4.training_pool(index, rows)
    assert [row["id"] for row in pool] == ["article-3"]
    assert excluded["spare_alias_ids"] == 1
    assert (excluded["protected_groups"], excluded["no_tfidf_features"],
            excluded["zero_svd"], excluded["zero_neural"]) == (1, 1, 1, 1)


def test_pool_ranking_matches_index_with_ties_caps_groups_and_nonpositive_scores(index):
    for method in poc4.METHODS:
        ranker = poc4.PoolRanker(index, list(range(len(index.rows))))
        liked = (0,)
        expected = [[row["id"], row["score"]] for row in index.recommend(
            {"liked": ["article-0"], "method": method, "limit": 5})["items"]]
        assert ranker.today(liked, method) == expected
        subset = poc4.PoolRanker(index, [0, 2, 3, 4, 5])
        assert all(row[0] in {"article-2", "article-3", "article-4"} for row in subset.today(liked, method))
        assert "article-5" not in {row[0] for row in ranker.today(liked, method)}


def test_publisher_cap_is_global_then_relaxed_and_interleaving_removes_repeats(index):
    for row in index.rows:
        row["publisher"] = "One"
    ranker = poc4.PoolRanker(index, list(range(8)))
    streams = [[(2, .9), (4, .8), (7, .7)], [(2, .9), (3, .8), (6, .7)]]
    result = ranker.select(streams, (0,), limit=5)
    assert [row[0] for row in result] == ["article-2", "article-3", "article-4", "article-6", "article-7"]
    assert len({row[0] for row in result}) == 5


def test_average_cosine_clustering_and_group_order_use_saved_width():
    vectors = np.zeros((5, 256))
    vectors[0, :2] = vectors[1, :2] = [1, 0]
    vectors[2, :2] = [0, 1]
    vectors[3, :2] = vectors[4, :2] = [-1, 0]
    tree = poc4.cluster_tree(vectors)
    labels = poc4.clusters(tree, 5, .2)
    assert labels[0] == labels[1] and labels[3] == labels[4] and len(set(labels)) == 3
    assert poc4.ordered_groups((0, 1, 2, 3, 4), labels) == [(0, 1), (3, 4), (2,)]
    assert len(set(poc4.clusters(tree, 5, 2))) == 1
    angles = np.array([0, .4, .8])
    chain = np.column_stack((np.cos(angles), np.sin(angles)))
    assert len(set(poc4.clusters(poc4.cluster_tree(chain), 3, .1))) == 2
    with pytest.raises(ValueError, match="nonzero"):
        poc4.cluster_tree(np.zeros((2, 256)))


def toy_pool():
    return [{"id": f"fiction-{topic}-{i}", "position": topic * 48 + i,
             "group": f"group-{topic}-{i}", "publisher": f"publisher-{i % 5}", "topic": str(topic)}
            for topic in range(4) for i in range(48)]


def test_sampling_is_reproducible_group_disjoint_and_has_exact_shapes(monkeypatch):
    monkeypatch.setattr(poc4, "PER_HALF", 8)
    pool = toy_pool()
    cases, details = poc4.sample_cases(pool)
    assert poc4.sample_cases(pool) == (cases, details)
    by_id = {row["id"]: row for row in pool}
    used = []
    for half in cases:
        assert len(half) == 48
        assert len({(case["type"], tuple(case["liked"])) for case in half}) == 48
        used.append({by_id[value]["group"] for case in half for value in case["liked"]})
        for case in half:
            topics, count = poc4.TYPES[case["type"]]
            assert len(case["liked"]) == topics * count
            assert len({by_id[value]["topic"] for value in case["liked"]}) == topics
    assert not used[0] & used[1]


def test_metrics_handle_missing_results_single_topics_and_three_singletons():
    pool = {str(i): {"topic": str(i // 2)} for i in range(6)}
    today = {method: [["0", 1.0]] for method in poc4.METHODS}
    new = {method: [["0", 1.0], ["2", .9], ["4", .8]] for method in poc4.METHODS}
    values = dict(zip(poc4.COLUMNS, poc4.metrics(
        {"liked": ["0", "2", "4"]}, [1, 2, 3], today, new, pool), strict=True))
    assert values["ari"] == 1 and values["one_group"] == 0
    assert values["tfidf_hits_today"] == .2 and values["tfidf_hits_new"] == .6
    assert values["tfidf_coverage_today"] == 1 / 3 and values["tfidf_coverage_new"] == 1
    single = poc4.metrics({"liked": ["0", "1"]}, [1, 1], today, today, pool)
    assert single[0] == single[1] == 1


def good_summary():
    return {name: {"profiles": 250, **{
        column: {"value": 1.0 if column in ("one_group", "ari") else .2, "interval": [.1, .3]}
        for column in poc4.COLUMNS}} for name in poc4.TYPES}


def test_gate_has_33_separate_checks_and_requires_positive_paired_gain():
    summary = good_summary()
    assert poc4.gate(summary)["fixed_met"] == 33 and poc4.gate(summary)["met"]
    summary["3x1"]["neural_coverage_delta"]["interval"] = [0, .3]
    assert poc4.gate(summary)["fixed_met"] == 33 and not poc4.gate(summary)["met"]
    summary["3x1"]["neural_coverage_delta"]["interval"] = [.1, .3]
    summary["1x3"]["svd_hits_delta"]["value"] = -.021
    assert poc4.gate(summary)["fixed_met"] == 32 and not poc4.gate(summary)["met"]
    summary["1x3"]["svd_hits_delta"]["value"] = -.02
    summary["1x3"]["svd_hits_delta"]["interval"] = [-.1, .1]
    assert poc4.gate(summary)["met"]


def test_cut_selection_obeys_fixed_checks_worst_gain_and_largest_cut():
    first, second = good_summary(), good_summary()
    assert poc4.choose_cut({"0.2": first, "0.3": second}) == .3
    second["3x3"]["tfidf_coverage_delta"]["value"] = .19
    assert poc4.choose_cut({"0.2": first, "0.3": second}) == .2
    first["1x3"]["one_group"]["value"] = .94
    assert poc4.choose_cut({"0.2": first, "0.3": second}) == .3


def test_bootstrap_uses_shared_group_multiplicity_and_is_paired(monkeypatch):
    monkeypatch.setattr(poc4, "PER_HALF", 2)
    monkeypatch.setattr(poc4, "DRAWS", 100)
    pool = [{"id": "a", "group": "g"}, {"id": "b", "group": "h"}]
    cases = [{"type": name, "liked": [value]} for name in poc4.TYPES for value in ("a", "b")]
    values = np.tile(np.array([[0.] * len(poc4.COLUMNS), [1.] * len(poc4.COLUMNS)]), (6, 1))
    actual = poc4.summaries(values, cases, pool, intervals=True)
    draws = np.random.default_rng(20261207).multinomial(2, [.5, .5], size=100)
    expected = np.quantile(draws[:, 1] / 2, [.025, .975])
    for name in poc4.TYPES:
        assert actual[name]["ari"]["value"] == .5
        assert np.allclose(actual[name]["ari"]["interval"], expected)
        assert actual[name]["tfidf_hits_delta"]["interval"] == actual[name]["neural_hits_delta"]["interval"]


def test_private_output_guards_escape_commit_symlink_and_overwrite(private, tmp_path):
    private.mkdir(parents=True)
    assert poc4.output_directory(private / "new") == private / "new"
    for path in (tmp_path / "outside", private.parent / "wrong/new", private):
        with pytest.raises((ValueError, FileExistsError)):
            poc4.output_directory(path)
    (private / "escape").symlink_to(tmp_path, target_is_directory=True)
    with pytest.raises(ValueError):
        poc4.output_directory(private / "escape/new")
    poc4.save(private / "once.json", {"safe": True})
    with pytest.raises(FileExistsError):
        poc4.save(private / "once.json", {})


def test_env_and_offline_guards_refuse_connections_and_existing_env(monkeypatch):
    monkeypatch.setenv("NEWS_ENV_FILE", "/dev/null")
    with pytest.raises(RuntimeError, match="NEWS_ENV_FILE"):
        poc4.require_no_env_file()
    with poc4.offline(), pytest.raises(RuntimeError, match="offline"):
        socket.create_connection(("127.0.0.1", 1))


def test_one_group_lists_are_equal_and_whole_snapshot_parity_is_asserted(index, private, monkeypatch):
    private.mkdir(parents=True)
    pool = [{"id": row["id"], "position": i, "group": index.groups[i],
             "publisher": row["publisher"], "topic": str(i % 2)} for i, row in enumerate(index.rows)]
    cases = [{"type": "1x3", "liked": ["article-0", "article-2", "article-4"]}]
    values, equalities = poc4.observations(index, pool, cases, (2.,), private / "observations.jsonl")
    assert values[0, 0, 0] == 1 and equalities == {"whole_snapshot": 3, "one_group": 3}
    monkeypatch.setattr(index, "recommend", lambda *_args: {"items": []})
    with pytest.raises(RuntimeError, match="Index.recommend"):
        poc4.observations(index, pool, cases, (2.,), private / "bad.jsonl")


def test_frozen_hashes_and_startup_changes_are_rejected(index_dir, private, monkeypatch):
    private.mkdir(parents=True)
    files = {name: "wrong" for name in ("pool.json", "tune.json", "check.json")}
    for name in files:
        poc4.save(private / name, [])
    poc4.save(private / "freeze.json", {"startup": poc4.STARTUP, "rules": poc4.rules(), "files": files})
    with pytest.raises(ValueError, match="hash differs"):
        poc4.load_frozen(private)
    frozen = read_json(private / "freeze.json")
    frozen["startup"] = {}
    (private / "freeze.json").write_text(json.dumps(frozen))
    with pytest.raises(ValueError, match="startup"):
        poc4.load_frozen(private)


def test_check_requires_saved_cut_and_tuning_cannot_repeat(private, monkeypatch):
    private.mkdir(parents=True)
    frozen = {"files": {}}
    with pytest.raises(ValueError, match="saved chosen cut"):
        poc4.chosen_cut(private, frozen)
    monkeypatch.setattr(poc4, "load_frozen", lambda _source: (frozen, None, [], [[], []]))
    poc4.save(private / "tune.started.json", {})
    with pytest.raises(FileExistsError, match="already"):
        poc4.run_phase("tune", private, private / "again")


def test_clean_tree_guard_checks_startup_and_current_commit(monkeypatch):
    clean = poc4.ensure_clean
    monkeypatch.setitem(poc4.STARTUP, "code_changed_since_commit", True)
    with pytest.raises(RuntimeError, match="clean"):
        clean()
    monkeypatch.setitem(poc4.STARTUP, "code_changed_since_commit", False)
    monkeypatch.setattr(poc4.harness, "_git", lambda *_args: "different")
    with pytest.raises(RuntimeError, match="clean"):
        clean()


def small_freeze(tmp_path, private, monkeypatch):
    from poc4_development import synthetic_snapshot
    snapshot, labels = synthetic_snapshot(tmp_path / "fiction", articles=240, training=192, protected=20)
    monkeypatch.setattr(poc4, "PER_HALF", 2)
    monkeypatch.setattr(poc4, "DRAWS", 40)
    original = poc4.load_inputs
    monkeypatch.setattr(poc4, "load_inputs", lambda path, label_path: original(path, label_path, (192, 193, 20)))
    poc4.freeze(snapshot, labels, private / "freeze")
    return private / "freeze"


def test_frozen_case_change_blocks_both_tune_and_check(tmp_path, private, monkeypatch):
    source = small_freeze(tmp_path, private, monkeypatch)
    (source / "check.json").write_text("[]\n")
    for phase in ("tune", "check"):
        with pytest.raises(ValueError, match="hash differs"):
            poc4.run_phase(phase, source, private / phase)


def test_full_lifecycle_saves_cut_before_check_and_cannot_run_twice(tmp_path, private, monkeypatch):
    source = small_freeze(tmp_path, private, monkeypatch)
    tuned = poc4.run_phase("tune", source, private / "tune")
    choice = (source / "chosen-cut.json").read_bytes()
    checked = poc4.run_phase("check", source, private / "check")
    assert checked["chosen_cut"] == tuned["chosen_cut"]
    assert (source / "chosen-cut.json").read_bytes() == choice
    for phase in ("tune", "check"):
        with pytest.raises(FileExistsError):
            poc4.run_phase(phase, source, private / f"{phase}-again")
    import poc4_verify
    verified = poc4_verify.recalculate(private)
    assert verified["verified"] and verified["phases"]["check"]["fixed_met"] == checked["gate"]["fixed_met"]
