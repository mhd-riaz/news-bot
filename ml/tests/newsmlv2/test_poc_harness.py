"""POC harness checks use made-up snapshot data only."""

from __future__ import annotations

import json
import importlib.util
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pytest

import newsmlv2.serve as serve
import newsmlv4.serving as serving
from newsrec.data import digest, read_json, write_json

spec = importlib.util.spec_from_file_location("poc_harness", Path(__file__).parents[2] / "poc" / "harness.py")
assert spec is not None and spec.loader is not None
harness = importlib.util.module_from_spec(spec)
spec.loader.exec_module(harness)
label_inventory = harness.label_inventory
rank_cases = harness.rank_cases
coverage = harness.coverage


def fake_mongo(monkeypatch, articles):
    class Client:
        def __init__(self, *_args, **_kwargs):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *_):
            pass

        def __getitem__(self, name):
            assert name == "news"
            return SimpleNamespace(articles=articles)

    monkeypatch.setattr(harness, "MongoClient", Client)
    monkeypatch.setattr(harness, "settings", lambda: ("mongodb://unit.test", "news"))


def test_inventory_excludes_test_aliases(index_dir, tmp_path):
    labels = tmp_path / "labels.jsonl"
    labels.write_text("\n".join(json.dumps(row) for row in (
        {"article_id": "article-0", "aliases": ["article-1"], "split": "train"},
        {"article_id": "article-2", "aliases": ["article-3"], "split": "test"},
    )))
    result = label_inventory(index_dir, labels)
    assert result["training_ids"] == ["article-0", "article-1"]
    assert result["protected_test_ids"] == 2
    labels.write_text(labels.read_text() + "\n" + json.dumps({
        "article_id": "article-4", "aliases": ["article-2"], "split": "train",
    }))
    with pytest.raises(ValueError, match="overlaps a protected test"):
        label_inventory(index_dir, labels)
    labels.write_text(json.dumps({"article_id": "article-5", "split": "dev"}))
    with pytest.raises(ValueError, match="unknown label split"):
        label_inventory(index_dir, labels)


def test_rank_cases_blinds_methods_and_refuses_overwrite(index_dir, tmp_path):
    output = tmp_path / "private"
    result = rank_cases(
        index_dir, output, [{"seed_id": "article-0"}], now=datetime(2026, 8, 4, tzinfo=UTC),
        aliases={"article-0": {"article-0", "old-0"}},
    )
    blind = json.loads((output / "blind.json").read_text())
    rankings = json.loads((output / "rankings.json").read_text())
    shown = json.loads((output / "shown.json").read_text())
    assert "method" not in str(blind)
    assert set(shown["ids"]) == {"article-0", *(item["id"] for item in blind[0]["items"])}
    assert shown["aliases"] == ["old-0"]
    assert "a" in shown["groups"]
    assert set(rankings[0]["methods"]) == {"neural", "tfidf"}
    assert result["hashes"]["blind.json"] == digest(output / "blind.json")
    assert result["harness_sha256"] == digest(Path(harness.__file__))
    with pytest.raises(FileExistsError):
        rank_cases(index_dir, output, [{"seed_id": "article-0"}],
                   now=datetime(2026, 8, 4, tzinfo=UTC))


def test_rank_cases_excludes_protected_groups(index_dir, tmp_path):
    now = datetime(2026, 8, 4, tzinfo=UTC)
    with pytest.raises(ValueError, match="protected test ID"):
        rank_cases(index_dir, tmp_path / "bad", [{"seed_id": "article-1"}],
                   now=now, excluded_ids={"article-1"})
    assert not (tmp_path / "bad").exists()
    output = tmp_path / "safe"
    result = rank_cases(index_dir, output, [{"seed_id": "article-0"}],
                        now=now, excluded_ids={"article-2"})
    assert result["protected_ids_excluded"] == 1
    assert "article-2" not in read_json(output / "shown.json")["ids"]
    assert "b" not in read_json(output / "shown.json")["groups"]
    with pytest.raises(ValueError, match="share a story group"):
        rank_cases(index_dir, tmp_path / "same-group", [{"seed_id": "article-0"}],
                   now=now, excluded_ids={"article-1"})
    assert not (tmp_path / "same-group").exists()
    assert harness.first_training_seed(index_dir, {"article-0", "article-3"}, {"article-1"}) == "article-3"


def test_coverage_replays_admission_and_needs_ten_complete_days(save_documents, tmp_path, monkeypatch):
    start = datetime(2026, 8, 1, tzinfo=UTC)
    hole = {datetime(2026, 8, 12, hour, tzinfo=UTC) for hour in (10, 11, 12)}
    window = [{
        "_id": f"article-{i:03}", "source_name": "Example",
        "title": f"Research scientists examine distant galaxy number {i}", "summary": "",
        "content": "Researchers published a study of distant stars and planets.",
        "collected_at": start + timedelta(hours=i), "published_at": start + timedelta(hours=i - 1),
    } for i in range(14 * 24) if start + timedelta(hours=i) not in hole]
    window.append({"_id": "short", "source_name": "Example", "title": "Short headline",
                   "summary": "", "content": "", "collected_at": start + timedelta(minutes=30),
                   "published_at": start})

    class Cursor(list):
        def batch_size(self, _size):
            return self

    class Articles:
        def find(self, query, projection):
            assert projection == harness.PROJECTION
            bounds = query["collected_at"]
            return Cursor(row for row in window if bounds["$gte"] <= row["collected_at"] < bounds["$lt"])

    fake_mongo(monkeypatch, Articles())
    monkeypatch.setattr(harness, "english_text", lambda _text: (True, 1.0))
    kept = [{"id": row["_id"], "collected_at": row["collected_at"].isoformat(),
             "published_at": row["published_at"].isoformat(), "date_verified": True}
            for row in window if row["_id"] != "short"]

    def snapshot(name, rows):
        directory = tmp_path / name
        save_documents(directory, rows)
        manifest = read_json(directory / "manifest.json")
        manifest.update({"collected_before": (start + timedelta(days=14)).isoformat(), "recent_days": 14})
        write_json(directory / "manifest.json", manifest)
        write_json(directory / "boilerplate.json", {})
        return directory

    result = coverage(snapshot("complete", kept))
    assert (result["window_articles"], result["recent_kept"]) == (334, 333)
    assert result["replay_matches_snapshot"]
    assert result["collection_days"]["2026-08-01"]["rejected"] == {"too_short": 1}
    assert list(result["edition_days"]) == [f"2026-08-{day:02}" for day in range(2, 14)]
    assert result["edition_days"]["2026-08-11"] == {"max_gap_hours": 1.0, "stories": 24, "complete": True}
    assert result["edition_days"]["2026-08-12"] == {"max_gap_hours": 4.0, "stories": 21, "complete": False}
    assert result["complete_days"] == 11 and result["coverage_proven"]
    assert result["followup_seed_days"] == ["2026-08-02", "2026-08-03", "2026-08-04"]

    trimmed = coverage(snapshot("trimmed", kept[1:]))
    assert trimmed["missing_from_snapshot"] == 1
    assert trimmed["complete_days"] == 0 and not trimmed["coverage_proven"]

    # A day with no verified story is not a usable edition, even if collection never paused.
    empty_days = {"2026-08-05", "2026-08-06"}
    unverified = [
        {**row, "date_verified": datetime.fromisoformat(row["published_at"]).astimezone(harness.INDIA)
         .date().isoformat() not in empty_days}
        for row in kept
    ]
    result = coverage(snapshot("unverified", unverified))
    assert result["replay_matches_snapshot"]
    assert [result["edition_days"][day] for day in sorted(empty_days)] == [
        {"max_gap_hours": 1.0, "stories": 0, "complete": False},
        {"max_gap_hours": 1.0, "stories": 0, "complete": False},
    ]
    assert result["complete_days"] == 9 and not result["coverage_proven"]


def test_edition_days_include_exact_boundaries():
    start = datetime(2026, 8, 2, tzinfo=harness.INDIA)
    cut = start + timedelta(hours=30)  # 2 Aug's edition closes at 3 Aug 06:00
    times = [start + timedelta(minutes=30 * step) for step in range(60)]
    assert harness.max_gaps(start, cut, times) == {"2026-08-02": 0.5}
    assert harness.max_gaps(start + timedelta(seconds=1), cut, times) == {}
    assert harness.max_gaps(start, cut - timedelta(seconds=1), times) == {}


def test_classify_runs_from_frozen_raw_fields(index_dir, tmp_path, monkeypatch):
    raw = {f"article-{i}": {
        "_id": f"article-{i}", "title": f"Raw title {i}", "summary": f"Raw summary {i}",
        "content": f"Raw body {i}", "topic": "science" if i % 2 else "sport", "confidence": 0.5,
        "model_version": "unit-model" if i < 6 else "older-model",
    } for i in range(8)}

    class Articles:
        def find(self, query, projection):
            assert set(projection) == {"title", "summary", "content", "topic", "confidence", "model_version"}
            return [raw[article_id] for article_id in query["_id"]["$in"] if article_id in raw]

    fake_mongo(monkeypatch, Articles())
    inputs = tmp_path / "inputs"
    assert harness.freeze_inputs(index_dir, inputs)["inputs_sha256"] == digest(inputs / "inputs.jsonl")
    seen = []

    class Model:
        metadata = {"model_version": "unit-model"}

        def __init__(self, _bundle):
            pass

        def input_text(self, title, summary, body):
            seen.append((title, summary, body))
            return title

        def route(self, texts):
            return ["science"] * len(texts), [0.75] * len(texts), [True] * len(texts)

    monkeypatch.setattr(harness, "MongoClient", None)  # classify must not touch the database
    monkeypatch.setattr(serve, "load", lambda _directory: object())
    monkeypatch.setattr(serving, "SidecarModel", Model)
    bundle = tmp_path / "bundle"
    bundle.mkdir()
    (bundle / "bundle.joblib").write_bytes(b"unit")
    result = harness.classify_snapshot(index_dir, inputs, tmp_path / "topics", bundle)
    assert seen[0] == ("Raw title 0", "Raw summary 0", "Raw body 0")
    assert (result["articles"], result["topics"]) == (8, {"science": 8})
    # Six stories carry the same model version; the odd-numbered three stored "science".
    assert (result["stored_same_model"], result["stored_topic_agreement"]) == (6, 3)
    assert result["stored_largest_confidence_gap"] == pytest.approx(0.25)

    short = tmp_path / "short"
    short.mkdir()
    (short / "inputs.jsonl").write_text("".join((inputs / "inputs.jsonl").read_text().splitlines(True)[:-1]))
    with pytest.raises(ValueError, match="do not match"):
        harness.classify_snapshot(index_dir, short, tmp_path / "topics-short", bundle)

    fake_mongo(monkeypatch, Articles())
    del raw["article-7"]
    with pytest.raises(ValueError, match="missing"):
        harness.freeze_inputs(index_dir, tmp_path / "partial")
    assert not (tmp_path / "partial").exists()


def test_cli_keeps_private_outputs_inside_ml_artifacts(index_dir, tmp_path, monkeypatch):
    output = tmp_path / "outside"
    monkeypatch.setattr("sys.argv", ["harness.py", "rank", str(index_dir), "--output", str(output),
                                     "--now", "2026-08-04T00:00:00+00:00"])
    with pytest.raises(SystemExit):
        harness.main()
    assert not output.exists()


def test_grouping_matrix_has_one_normalised_float32_row_per_story():
    rows = [{"text": f"market{n % 3} policy{n % 2} report{n % 5}"} for n in range(10)]
    matrix = harness.grouping_matrix(rows)
    assert matrix.shape[0] == 10 and matrix.format == "csr" and matrix.dtype == np.float32
    assert np.allclose(np.sqrt(matrix.multiply(matrix).sum(axis=1)), 1, atol=1e-6)