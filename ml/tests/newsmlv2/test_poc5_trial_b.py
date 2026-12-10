"""POC.5 Trial B tests use made-up pair data and story text only."""

from __future__ import annotations

import csv
import importlib.util
import itertools
from pathlib import Path

import numpy as np
import pytest

spec = importlib.util.spec_from_file_location(
    "poc5_trial_b", Path(__file__).parents[2] / "poc/poc5_trial_b.py"
)
assert spec is not None and spec.loader is not None
trial_b = importlib.util.module_from_spec(spec)
spec.loader.exec_module(trial_b)


def made_up_populations():
    pairs = (list(itertools.combinations(range(184), 2))
             + list(itertools.combinations(range(184, 195), 2))
             + list(itertools.combinations(range(195, 199), 2)))
    counts = trial_b.BAND_POPULATIONS
    scores = np.concatenate([
        np.full(counts[0], 0.1), np.full(counts[1], 0.45), np.full(counts[2], 0.55),
        np.full(counts[3], 0.65), np.full(counts[4], 0.75), np.full(counts[5], 0.85),
        np.full(counts[6], 0.95),
    ])
    separated = [(199 + 2 * n, 200 + 2 * n) for n in range(20)]
    return {
        "ids": [f"story-{n:03}" for n in range(239)],
        "groups": ["largest"] * 184 + ["middle"] * 11 + ["small"] * 4
        + [f"single-{n}" for n in range(40)],
        "cogrouped": {"i": np.array([pair[0] for pair in pairs]),
                      "j": np.array([pair[1] for pair in pairs]), "sim": scores},
        "separated": {"i": np.array([pair[0] for pair in separated]),
                      "j": np.array([pair[1] for pair in separated]),
                      "sim": np.linspace(0.5, 0.9, 20)},
        "rule": "linkage-0.5",
        "manifest": {"inputs": {"documents_sha256": "documents-hash"}, "result_sha256": "result-hash"},
        "manifest_path": Path("frozen.json"),
    }


def test_trial_b_uses_frozen_bands_with_explicit_edges_and_weighted_population():
    loaded = made_up_populations()
    sampled = trial_b.make_sample(loaded, seed=7)
    by_band = {name: [item for item in sampled if item["category"] == "same_group" and item["band"] == name]
               for name in trial_b.BAND_NAMES}

    assert [len(by_band[name]) for name in trial_b.BAND_NAMES] == list(trial_b.BAND_SAMPLES)
    assert all(len(items) * items[0]["weight"] == pytest.approx(
        sum(1 for score in loaded["cogrouped"]["sim"] if trial_b.BAND_EDGES[i] <= score
            and (i == len(trial_b.BAND_NAMES) - 1 or score < trial_b.BAND_EDGES[i + 1])))
               for i, (name, items) in enumerate(by_band.items()))
    assert sum(map(len, by_band.values())) == 100


def test_trial_b_selects_distinct_chain_ends_and_near_misses():
    sampled = trial_b.make_sample(made_up_populations(), seed=7)
    assert len(sampled) == 140
    assert len({tuple(sorted((item["i"], item["j"]))) for item in sampled}) == 140

    selected = {tuple(sorted((item["i"], item["j"]))) for item in sampled}
    chain = [item for item in sampled if item["category"] == "chain_end"]
    near = [item for item in sampled if item["category"] == "near_miss"]
    assert len(chain) == len(near) == 20
    assert all(item["i"] < 184 and item["j"] < 184 for item in chain)
    assert sorted(item["cosine"] for item in near) == pytest.approx(
        list(np.linspace(0.5, 0.9, 20)[-20:]))
    assert all(tuple(sorted((item["i"], item["j"]))) in selected for item in chain + near)


def test_trial_b_rejects_insufficient_band_population_and_duplicate_story_ids():
    loaded = made_up_populations()
    loaded["cogrouped"]["sim"][:27] = 0.45
    with pytest.raises(ValueError, match="band"):
        trial_b.make_sample(loaded)

    loaded = made_up_populations()
    loaded["ids"][1] = loaded["ids"][0]
    with pytest.raises(ValueError, match="story IDs"):
        trial_b.make_sample(loaded)


def write_sheet(tmp_path, monkeypatch, story):
    monkeypatch.setattr(trial_b, "ALLOWED", tmp_path)
    loaded = made_up_populations()
    sample = trial_b.make_sample(loaded, seed=7)
    stories = {story_id: story(story_id) for story_id in loaded["ids"]}
    loaded["manifest_path"] = tmp_path / "frozen.json"
    loaded["manifest_path"].write_text("{}")
    loaded["code_commit"] = "test123"
    output = tmp_path / "trial-b"
    return output, trial_b.save_outputs(output, loaded, sample, stories)


def test_private_sheet_is_blinded_and_records_only_short_display_text(tmp_path, monkeypatch):
    output, summary = write_sheet(tmp_path, monkeypatch, lambda story_id: {
        "headline": f"Headline {story_id}", "publisher": "Example",
        "published_at": "2026-12-01T00:00:00+00:00", "display": f"Short summary for {story_id}"})

    sheet = (output / "grade-sheet.csv").read_text(encoding="utf-8")
    assert len(sheet.splitlines()) == 141
    assert "grade" in sheet.splitlines()[0] and "note" in sheet.splitlines()[0]
    assert "same_group" not in sheet and "cosine" not in sheet and "weight" not in sheet
    assert "Short summary for story-" in sheet
    assert summary["pair_counts"]["unique_pairs"] == 140
    assert set(summary["files"]) == {"grade-sheet.csv", "grading-guide.txt", "pair-key.json",
                                     "shown-story-ids.json"}
    assert (output / "manifest.json").exists()
    assert (output.stat().st_mode & 0o777) == 0o700
    assert all((output / name).stat().st_mode & 0o077 == 0 for name in summary["files"])


def test_sheet_cells_that_a_spreadsheet_could_read_as_a_formula_become_plain_text():
    for value in ("=SUM(A1)", "+1", "-1", "@cmd", " =1+1", "\t=1+1", "\r=1+1", "\n@x", "\tplain"):
        assert trial_b.sheet_cell(value) == "'" + value
    for value in ("", "Plain headline", "A = B", "5 - 3", "2026-12-01T00:00:00+00:00"):
        assert trial_b.sheet_cell(value) == value


def test_every_story_column_in_the_written_sheet_is_escaped(tmp_path, monkeypatch):
    output, _ = write_sheet(tmp_path, monkeypatch, lambda story_id: {
        "headline": f'=HYPERLINK("http://example.test","{story_id}")', "publisher": "+Example",
        "published_at": "-1", "display": f"@SUM({story_id})"})

    with (output / "grade-sheet.csv").open(encoding="utf-8", newline="") as stream:
        rows = list(csv.DictReader(stream))
    story_columns = [name for name in trial_b.SHEET_FIELDS if name not in ("pair_code", "grade", "note")]
    assert len(rows) == 140 and len(story_columns) == 8
    assert all(row[name].startswith("'") for row in rows for name in story_columns)
    assert all(row["headline_a"].startswith("'=HYPERLINK(") for row in rows)
    assert all(row["pair_code"].startswith("pair-") and not row["grade"] and not row["note"] for row in rows)
