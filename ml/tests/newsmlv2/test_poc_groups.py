"""POC.1 checks use made-up data only; the trial on real snapshots is run separately."""

from __future__ import annotations

import importlib.util
import json
from pathlib import Path

import numpy as np
import pytest
from scipy import sparse

from newsrec.data import read_json, write_json
from newsrec.model import story_groups

spec = importlib.util.spec_from_file_location(
    "poc1_groups", Path(__file__).parents[2] / "poc" / "poc1_groups.py"
)
assert spec is not None and spec.loader is not None
poc1 = importlib.util.module_from_spec(spec)
spec.loader.exec_module(poc1)


def test_new_groups_match_old_on_random_sets_that_hit_every_case():
    result = poc1.random_sets(20)
    assert result["identical_every_set"], result["sets_with_different_groups"]
    cases = result["cases"]
    # Without these the sets would prove little.
    for name in ("pairs_at_or_above_cut", "pairs_just_below_cut", "recurring_blocked",
                 "pairs_with_missing_date", "equal_url_or_hash_rows", "groups_merged_away"):
        assert cases[name] > 0, name


def test_cut_edge_and_nan_scores_are_treated_like_the_old_loop():
    def rows(titles):
        return [{"id": f"a{n}", "title": title, "text": "x", "publisher": "P", "published_at": None}
                for n, title in enumerate(titles)]

    same = rows(["one two three four", "one two three four"])
    cut = np.float32(0.9)
    cases = {  # score of the second row against the first -> expected groups
        "exactly the cut": (cut, ["a0", "a0"]),
        "just below": (np.nextafter(cut, np.float32(0)), ["a0", "a1"]),
        "just above": (np.nextafter(cut, np.float32(1)), ["a0", "a0"]),
    }
    for name, (second, expected) in cases.items():
        matrix = sparse.csr_matrix(np.array([[1, 0], [second, 0]], dtype=np.float32))
        assert story_groups(same, matrix) == expected, name
        assert poc1.story_groups_fast(same, matrix) == expected, name
    # A NaN score is not below the cut, so the old loop kept the pair.
    matrix = sparse.csr_matrix(np.array([[np.nan, 0], [1, 0]], dtype=np.float32))
    assert story_groups(same, matrix) == ["a0", "a0"]
    assert poc1.story_groups_fast(same, matrix) == ["a0", "a0"]


def test_batch_edges_tiny_inputs_and_float64_match_the_old_loop():
    # Identical stories placed across the 64-row batch edges.
    rows = [{"id": f"a{n:03}", "title": f"unique{n} words here now", "text": f"unique{n} words here now",
             "publisher": "P", "published_at": None} for n in range(131)]
    for first, second in ((63, 64), (127, 128), (0, 130)):
        rows[second]["title"] = rows[first]["title"]
        rows[second]["text"] = rows[first]["text"]
    matrix = poc1.small_matrix(rows)
    old = story_groups(rows, matrix)
    assert poc1.story_groups_fast(rows, matrix) == old
    assert (old[64], old[128], old[130]) == ("a063", "a127", "a000")
    assert len(set(old)) == 131 - 3
    # Float64 scores and a matrix with no rows or one row.
    rows = poc1.random_set(poc1.SEED + 3)
    wide = poc1.small_matrix(rows).astype(np.float64)
    assert poc1.story_groups_fast(rows, wide) == story_groups(rows, wide)
    for count in (0, 1):
        few = rows[:count]
        empty = sparse.csr_matrix((count, 3), dtype=np.float32)
        assert poc1.story_groups_fast(few, empty) == story_groups(few, empty)


def test_one_run_maps_each_variant_to_its_own_function(save_documents, tmp_path, monkeypatch):
    rows = poc1.random_set(poc1.SEED)
    snapshot = tmp_path / "snapshot"
    save_documents(snapshot, rows)
    write_json(snapshot / "groups.json", ["x"] * len(rows))
    monkeypatch.setattr(poc1, "story_groups", lambda rows, matrix: ["old"] * len(rows))
    monkeypatch.setattr(poc1, "story_groups_fast", lambda rows, matrix: [row["id"] for row in rows])
    matrix_path = tmp_path / "matrix.npz"
    sparse.save_npz(matrix_path, poc1.small_matrix(rows))
    assert poc1.one_run(snapshot, matrix_path, "old")["groups"] == 1
    assert poc1.one_run(snapshot, matrix_path, "new")["groups"] == len(rows)


def test_a_wrong_cut_makes_the_comparison_fail(monkeypatch):
    # The equality check must be able to fail: with the cut moved, old and new disagree.
    monkeypatch.setattr(poc1, "CUT", 0.85)
    assert poc1.random_sets(10)["sets_with_different_groups"]
    monkeypatch.setattr(poc1, "CUT", 0.95)
    assert poc1.random_sets(10)["sets_with_different_groups"]


def test_trial_runs_each_version_in_its_own_process(save_documents, tmp_path, monkeypatch):
    rows = poc1.random_set(poc1.SEED)
    matrix = poc1.small_matrix(rows)
    snapshot = tmp_path / "snapshot"
    save_documents(snapshot, rows)
    write_json(snapshot / "groups.json", story_groups(rows, matrix))
    monkeypatch.setattr(poc1.harness, "grouping_matrix", poc1.small_matrix)
    monkeypatch.setattr(poc1, "RUNS", 1)
    monkeypatch.setattr(poc1, "ARTIFACTS", tmp_path)

    result = poc1.trial([snapshot], tmp_path / "out")
    report = result["snapshots"]["snapshot"]
    assert [run["variant"] for run in report["runs"]] == ["old", "new"]
    assert report["identical_every_run"] and report["all_equal_saved_groups"]
    assert report["articles"] == len(rows) and report["runs"][0]["peak_memory"] > 0
    assert result["bar"]["verdict"] == "not met"  # no 30,000-story snapshot was given
    assert not result["bar"]["met_on_medians"] and not result["bar"]["met_on_worst_runs"]
    assert read_json(tmp_path / "out" / "result.json")["bar"] == result["bar"]
    with pytest.raises(FileExistsError):
        poc1.trial([snapshot], tmp_path / "out")


def report_for(peaks, *, articles=30_000, speedup=6.0):
    """A saved-trial shape: `peaks` maps each variant to its three peak-memory values in MB."""
    runs = [{"variant": variant, "peak_memory": mb * 1e6, "peak_memory_before": 600e6}
            for variant, values in peaks.items() for mb in values]
    return {"snap": {"articles": articles, "runs": runs, "identical_every_run": True,
                     "all_equal_saved_groups": True, "median_speedup": speedup}}


def test_memory_verdict_follows_the_worst_run_not_only_the_median():
    # Median +14.6%, one faster run +25.7%: passes on medians only, so it is unresolved.
    bar = poc1.score_bar(report_for({"old": [621, 621, 621], "new": [621, 711, 781]}))
    assert bar["met_on_medians"] and not bar["met_on_worst_runs"]
    assert bar["verdict"].startswith("unresolved")
    assert bar["max_worst_run_memory_ratio"] == pytest.approx(781 / 621)
    assert bar["max_memory_ratio_of_medians"] == pytest.approx(711 / 621)
    # Every run within +20%: met on both bases.
    assert poc1.score_bar(report_for({"old": [621] * 3, "new": [621, 640, 700]}))["verdict"] == "met"
    # Over the bar on both bases, too slow, or no 30,000-story snapshot: not met.
    assert poc1.score_bar(report_for({"old": [600] * 3, "new": [800] * 3}))["verdict"] == "not met"
    assert poc1.score_bar(report_for({"old": [600] * 3, "new": [600] * 3}, speedup=4.9))["verdict"] == "not met"
    assert poc1.score_bar(report_for({"old": [600] * 3, "new": [600] * 3}, articles=20_000))["verdict"] == "not met"


def test_rescore_reads_a_saved_trial_and_lists_memory_growth(tmp_path, monkeypatch):
    monkeypatch.setattr(poc1, "ARTIFACTS", tmp_path)
    source = tmp_path / "trial.json"
    write_json(source, {"commit": "abc", "snapshots": report_for({"old": [621] * 3, "new": [621, 711, 781]})})
    result = poc1.rescore(source, tmp_path / "rescored")
    assert result["source_commit"] == "abc" and result["source_sha256"] == poc1.harness.digest(source)
    assert result["bar"]["verdict"].startswith("unresolved")
    assert result["memory_growth_mb_above_load_peak"]["snap"] == {
        "old": [21.0, 21.0, 21.0], "new": [21.0, 111.0, 181.0]}
    with pytest.raises(FileExistsError):
        poc1.rescore(source, tmp_path / "rescored")
    monkeypatch.setattr(poc1, "ARTIFACTS", tmp_path / "elsewhere")
    with pytest.raises(ValueError, match="inside"):
        poc1.rescore(source, tmp_path / "outside")


def test_trial_refuses_outputs_outside_artifacts_and_shows_a_failed_run(save_documents, tmp_path, monkeypatch):
    rows = poc1.random_set(poc1.SEED)
    snapshot = tmp_path / "snapshot"
    save_documents(snapshot, rows)
    (snapshot / "groups.json").write_text("not json")  # the child run reads it last and crashes
    monkeypatch.setattr(poc1.harness, "grouping_matrix", poc1.small_matrix)
    monkeypatch.setattr(poc1, "RUNS", 1)
    monkeypatch.setattr(poc1, "ARTIFACTS", tmp_path / "elsewhere")
    with pytest.raises(ValueError, match="inside"):
        poc1.trial([snapshot], tmp_path / "out")
    assert not (tmp_path / "out").exists()
    monkeypatch.setattr(poc1, "ARTIFACTS", tmp_path)
    with pytest.raises(RuntimeError, match="run failed"):
        poc1.trial([snapshot], tmp_path / "failed")


def test_cli_keeps_private_outputs_inside_ml_artifacts(tmp_path, monkeypatch):
    output = tmp_path / "outside"
    monkeypatch.setattr("sys.argv", ["poc1_groups.py", "random-sets", "--output", str(output)])
    with pytest.raises(SystemExit):
        poc1.main()
    assert not output.exists()


def test_random_set_is_repeatable():
    assert json.dumps(poc1.random_set(5)) == json.dumps(poc1.random_set(5))
    assert json.dumps(poc1.random_set(5)) != json.dumps(poc1.random_set(6))
