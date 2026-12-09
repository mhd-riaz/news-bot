"""POC.2 uses made-up text and a small encoder; no database or downloaded model."""

from __future__ import annotations

import hashlib
import importlib.util
import json
import sys
import threading
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pytest

from newsmlv4 import train
from newsmlv4.serving import SidecarModel

spec = importlib.util.spec_from_file_location(
    "poc2_classifier", Path(__file__).parents[2] / "poc/poc2_classifier.py"
)
assert spec is not None and spec.loader is not None
poc2 = importlib.util.module_from_spec(spec)
spec.loader.exec_module(poc2)


def vectors(texts):
    return np.array([[len(t) / 100, sum(map(ord, t)) % 17 / 17, t.count("goal")]
                     for t in texts], dtype=np.float32)


@pytest.fixture
def classifier():
    texts = np.array([f"{topic} update {i} goal" if topic == "sport" else f"{topic} chip report {i}"
                      for topic in ("sport", "technology") for i in range(20)], dtype=object)
    labels = np.repeat(["sport", "technology"], 20)
    folds = train.cross_fit("hybrid_svc", texts, labels, method="sigmoid", folds=5,
                            seed=poc2.SEED, encoder=vectors)
    return train.V4Classifier(folds, np.unique(labels), 0.7, {})


def test_real_five_fold_calibration_keeps_outputs_and_encodes_once_per_request(classifier, monkeypatch):
    # Follow the real SentenceEmbedder path, without loading a real encoder.
    calls = []

    class Encoder:
        def encode(self, texts, **kwargs):
            calls.append(tuple(texts))
            return vectors(texts)

    for fold in classifier.folds:
        fold.calibrated_classifiers_[0].estimator.estimator.set_params(features__semantic__encoder=None)
    monkeypatch.setattr(train, "_sentence_model", lambda *_: Encoder())
    new = poc2.encode_once(classifier)
    texts = ["goal update", "chip report", "goal update"]
    old_answer = poc2.answer(classifier, texts)
    assert len(calls) == 5
    calls.clear()
    new_answer = poc2.answer(new, texts)
    assert len(calls) == 1
    assert poc2.compare(old_answer, new_answer)["equal"]
    assert poc2.REQUEST.get() is None
    poc2.answer(new, list(reversed(texts)))
    assert len(calls) == 2
    topics, scores, filed = SidecarModel(new).route(texts)
    for key, value in (("topics", topics), ("scores", scores), ("filed", filed)):
        np.testing.assert_array_equal(new_answer[key], value)
    assert train._EMBEDDINGS is None
    assert type(classifier.folds[0].calibrated_classifiers_[0].estimator.estimator
                .named_steps["features"].transformer_list[1][1]) is train.SentenceEmbedder


def test_cache_is_thread_local_and_cleared_after_an_error(monkeypatch):
    barrier = threading.Barrier(4, timeout=10)

    def transform(self, texts):
        barrier.wait()
        return vectors(texts)

    monkeypatch.setattr(train.SentenceEmbedder, "transform", transform)
    embedder = poc2.RequestEmbedder()

    def request(number):
        token = poc2.REQUEST.set({})
        try:
            texts = [f"request {number}"]
            got = embedder.transform(texts)
            np.testing.assert_array_equal(got, vectors(texts))
            assert embedder.transform(texts) is got
            return len(poc2.REQUEST.get())
        finally:
            poc2.REQUEST.reset(token)

    with ThreadPoolExecutor(max_workers=4) as pool:
        assert list(pool.map(request, range(4))) == [1, 1, 1, 1]
    assert poc2.REQUEST.get() is None
    with pytest.raises(RuntimeError, match="outside a request"):
        embedder.transform(["made up"])

    def fail(*_):
        raise ValueError("synthetic failure")

    monkeypatch.setattr(train.V4Classifier, "probabilities", fail)
    model = poc2.EncodeOnceClassifier((), np.array(["sport"]), 0.7, {})
    with pytest.raises(ValueError, match="synthetic failure"):
        model.probabilities(["made up"])
    assert poc2.REQUEST.get() is None


def test_nonmatching_encoders_and_parallel_feature_jobs_are_refused(classifier):
    pipeline = classifier.folds[0].calibrated_classifiers_[0].estimator.estimator
    pipeline.set_params(features__semantic__revision="other")
    with pytest.raises(ValueError, match="identical sentence encoder"):
        poc2.encode_once(classifier)
    pipeline.set_params(features__n_jobs=2)
    with pytest.raises(ValueError, match="sequential feature transforms"):
        poc2.encode_once(classifier)


def test_sampling_is_seeded_and_does_not_copy_stored_topics(tmp_path):
    source = tmp_path / "synthetic.jsonl"
    rows = [{"id": f"s{i}", "title": f"Made up title {i}", "summary": "", "content": "Fiction.",
             "stored": {"topic": "unused"}} for i in range(20)]
    source.write_text("".join(json.dumps(r) + "\n" for r in rows), encoding="utf-8")
    sha = hashlib.sha256(source.read_bytes()).hexdigest()
    first, second = tmp_path / "first.jsonl", tmp_path / "second.jsonl"
    a = poc2.sample_inputs(source, first, count=10, expected_hash=sha, population=20)
    b = poc2.sample_inputs(source, second, count=10, expected_hash=sha, population=20)
    assert a == b
    sampled = [json.loads(line) for line in first.read_text().splitlines()]
    assert len(sampled) == len({row["id"] for row in sampled}) == 10
    assert all(set(row) == {"id", "title", "summary", "content"} for row in sampled)
    assert all(row["content"] == "Fiction." for row in sampled)
    with pytest.raises(ValueError, match="hash differs"):
        poc2.sample_inputs(source, tmp_path / "bad", expected_hash="wrong")


def test_probability_and_routing_mismatches_cannot_pass():
    original = {"probabilities": np.array([[0.7, 0.3]]), "scores": np.array([0.7]),
                "topics": np.array(["sport"]), "filed": np.array([True])}
    for key, changed in (("probabilities", np.array([[0.70000001, 0.29999999]])),
                         ("scores", np.array([0.70000001])),
                         ("topics", np.array(["unsorted"])), ("filed", np.array([False])),
                         ("probabilities", np.array([[np.nan, 0.3]]))):
        assert not poc2.compare(original, {**original, key: changed})["equal"]


def test_memory_keeps_both_bases_and_the_owner_choice():
    runs = []
    for batch in (*poc2.BATCHES, 0):
        for variant in ("old", "new"):
            for repeat in range(3):
                runs.append({"batch": batch, "concurrent": batch == 0, "variant": variant,
                             "seconds": 4 if variant == "old" else 1,
                             "peak_memory": 100 if variant == "old" else (101, 105, 120)[repeat],
                             "requests": 1000, "all_concurrent_equal": True})
    result = poc2.score_bar(runs, [{"equal": True}])
    assert result["met_on_medians"] and not result["met_on_worst_runs"]
    assert result["verdict"] == result["memory_verdict"] == "unresolved"
    for run in runs:
        if run["variant"] == "new":
            run["peak_memory"] = 101
    assert poc2.score_bar(runs, [{"equal": True}])["verdict"] == "unresolved"
    assert poc2.score_bar(runs, [{"equal": False}])["verdict"] == "not met"
    runs[-1]["all_concurrent_equal"] = False
    assert poc2.score_bar(runs, [{"equal": True}])["verdict"] == "not met"


def test_output_guard_follows_symlinks_and_request_plan_has_1000_cases(tmp_path, monkeypatch):
    monkeypatch.setattr(poc2, "OUTPUT_ROOT", tmp_path / "private")
    root = tmp_path / "private"
    root.mkdir()
    (root / "escape").symlink_to(tmp_path, target_is_directory=True)
    for path in (root, tmp_path / "outside", root / "escape/leak"):
        with pytest.raises(ValueError, match="output must"):
            poc2.output_directory(path)
    assert poc2.output_directory(root / "safe") == root / "safe"
    requests = poc2.request_plan()
    assert requests == poc2.request_plan()
    assert [len(thread) for thread in requests] == [250] * 4
    flat = [(r["batch"], r["start"]) for thread in requests for r in thread]
    assert len(set(flat)) == 1000
    assert all(0 <= start < start + batch <= 2000 for batch, start in flat)


def test_serial_and_concurrent_runner_use_the_saved_one_at_a_time_answers(
    classifier, tmp_path, monkeypatch
):
    root = tmp_path / "private"
    root.mkdir()
    monkeypatch.setattr(poc2, "OUTPUT_ROOT", root)
    monkeypatch.setattr(poc2, "MODEL", root)
    (root / "bundle.joblib").write_bytes(b"synthetic bundle fingerprint")
    monkeypatch.setattr(poc2, "load", lambda _: classifier)
    monkeypatch.setitem(sys.modules, "torch", SimpleNamespace(
        set_num_threads=lambda _: None, set_num_interop_threads=lambda _: None,
        get_num_threads=lambda: 1, get_num_interop_threads=lambda: 1))
    sample = root / "sample.jsonl"
    sample.write_text("".join(json.dumps({"id": f"s{i}", "title": f"Made up goal {i}",
                                         "summary": "Fictional chip report", "content": ""}) + "\n"
                              for i in range(10)), encoding="utf-8")
    for batch in poc2.BATCHES:
        poc2.one_run(sample, root / f"new-b{batch}-r0", "new", batch=batch, concurrent=False)
    monkeypatch.setattr(poc2, "request_plan",
                        lambda _: [[{"batch": 1, "start": i % 10} for i in range(250)]] * 4)
    result = poc2.one_run(sample, root / "concurrent", "new", batch=1,
                          concurrent=True, references=root)
    assert result["requests"] == 1000 and result["all_concurrent_equal"]
    assert result["max_concurrent_probability_gap"] == 0
    with np.load(root / "new-b1-r0/answers.npz", allow_pickle=False) as saved:
        wrong = dict(saved)
    wrong["scores"] += 0.1
    np.savez(root / "new-b1-r0/answers.npz", **wrong)
    result = poc2.one_run(sample, root / "bad-reference", "new", batch=1,
                          concurrent=True, references=root)
    assert not result["all_concurrent_equal"]
