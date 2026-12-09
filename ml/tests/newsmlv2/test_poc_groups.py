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

    # Exactly the cut in float32, just under it, and just over it.
    for second in (0.9, np.nextafter(np.float32(0.9), np.float32(0)), np.nextafter(np.float32(0.9), np.float32(1))):
        matrix = sparse.csr_matrix(np.array([[1, 0], [second, 0]], dtype=np.float32))
        same = rows(["one two three four", "one two three four"])
        assert poc1.story_groups_fast(same, matrix) == story_groups(same, matrix)
    # A NaN score is not below the cut, so the old loop kept the pair.
    matrix = sparse.csr_matrix(np.array([[np.nan, 0], [1, 0]], dtype=np.float32))
    same = rows(["one two three four", "one two three four"])
    assert story_groups(same, matrix) == ["a0", "a0"]
    assert poc1.story_groups_fast(same, matrix) == ["a0", "a0"]


def test_trial_runs_each_version_in_its_own_process(save_documents, tmp_path, monkeypatch):
    rows = poc1.random_set(poc1.SEED)
    matrix = poc1.small_matrix(rows)
    snapshot = tmp_path / "snapshot"
    save_documents(snapshot, rows)
    write_json(snapshot / "groups.json", story_groups(rows, matrix))
    monkeypatch.setattr(poc1.harness, "grouping_matrix", poc1.small_matrix)
    monkeypatch.setattr(poc1, "RUNS", 1)

    result = poc1.trial([snapshot], tmp_path / "out")
    report = result["snapshots"]["snapshot"]
    assert [run["variant"] for run in report["runs"]] == ["old", "new"]
    assert report["identical_every_run"] and report["all_equal_saved_groups"]
    assert report["articles"] == len(rows) and report["runs"][0]["peak_memory"] > 0
    assert not result["bar"]["met"]  # no 30,000-story snapshot was given
    assert read_json(tmp_path / "out" / "result.json")["bar"] == result["bar"]
    with pytest.raises(FileExistsError):
        poc1.trial([snapshot], tmp_path / "out")


def test_cli_keeps_private_outputs_inside_ml_artifacts(tmp_path, monkeypatch):
    output = tmp_path / "outside"
    monkeypatch.setattr("sys.argv", ["poc1_groups.py", "random-sets", "--output", str(output)])
    with pytest.raises(SystemExit):
        poc1.main()
    assert not output.exists()


def test_random_set_is_repeatable():
    assert json.dumps(poc1.random_set(5)) == json.dumps(poc1.random_set(5))
    assert json.dumps(poc1.random_set(5)) != json.dumps(poc1.random_set(6))
