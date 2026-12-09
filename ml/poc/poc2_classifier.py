"""POC.2: share sentence vectors within one request, never between requests.

From ml/, with NEWS_ENV_FILE=/nonexistent/x.env:
  uv run --no-sync python poc/poc2_classifier.py trial --output artifacts/poc/poc-2/<commit>
No database, labels, production edits or network downloads. All outputs stay private.
"""

from __future__ import annotations

import argparse
import copy
import hashlib
import json
import os
import platform
import random
import resource
import statistics
import subprocess
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from contextvars import ContextVar
from pathlib import Path
from typing import Sequence

import numpy as np
from sklearn.pipeline import FeatureUnion
from threadpoolctl import threadpool_limits

sys.path.insert(0, str(Path(__file__).resolve().parent))
import harness  # noqa: E402
from newsmlv2.serve import load  # noqa: E402
from newsmlv4 import train  # noqa: E402
from newsmlv4.serving import SidecarModel  # noqa: E402
from newsrec.data import digest, read_json, write_json  # noqa: E402

HERE = Path(__file__).resolve()
ML = HERE.parents[1]
OUTPUT_ROOT = ML / "artifacts/poc/poc-2"
INPUTS = ML / "artifacts/poc/poc-0/362afea/inputs/inputs.jsonl"
INPUT_SHA256 = "82e89d2fe982d75fa3eabe5b0e30429b65acfe6c5dad50fb77fd875c876a5577"
MODEL = ML / "models/classifier/v4-ai-072b01a9ceaf"
SEED, STORIES, RUNS = 20261207, 2000, 3
BATCHES = (1, 10, 50, 100)
TOLERANCE, MIN_SPEEDUP, MAX_MEMORY = 1e-9, 3.0, 1.10
LIBRARIES = (*harness.CLASSIFIER_LIBRARIES, "threadpoolctl")
STARTUP = {**harness.provenance(*LIBRARIES), "trial_sha256": digest(HERE),
           "platform": platform.platform(), "machine": platform.machine(),
           "cpu_count": os.cpu_count(), "uv_lock_sha256": digest(ML / "uv.lock")}
CacheKey = tuple[str, str, int, tuple[str, ...]]
REQUEST: ContextVar[dict[CacheKey, np.ndarray] | None] = ContextVar("poc2_request", default=None)


class RequestEmbedder(train.SentenceEmbedder):
    def transform(self, X) -> np.ndarray:
        cache = REQUEST.get()
        if cache is None:
            raise RuntimeError("request embedder called outside a request")
        texts = tuple(str(text) for text in X)
        key = (self.model_name, self.revision, id(self.encoder), texts)
        if key not in cache:
            cache[key] = super().transform(texts)
        return cache[key]


class EncodeOnceClassifier(train.V4Classifier):
    def probabilities(self, texts: Sequence[str]) -> np.ndarray:
        token = REQUEST.set({})
        try:
            return super().probabilities(texts)
        finally:
            REQUEST.reset(token)


def encode_once(model: train.V4Classifier) -> EncodeOnceClassifier:
    """Adapt a private copy before serving; fitted weights and calibration stay unchanged."""
    folds = copy.deepcopy(model.folds)
    identities = set()
    count = 0
    for fold in folds:
        for calibrated in fold.calibrated_classifiers_:
            pipeline = calibrated.estimator.estimator
            params = pipeline.get_params(deep=True)
            if any(isinstance(v, FeatureUnion) and v.n_jobs not in (None, 1) for v in params.values()):
                raise ValueError("the request cache requires sequential feature transforms")
            replacements = {}
            for name, value in params.items():
                if isinstance(value, train.SentenceEmbedder):
                    identities.add((value.model_name, value.revision, id(value.encoder)))
                    replacements[name] = RequestEmbedder(**value.get_params(deep=False))
                    count += 1
            pipeline.set_params(**replacements)
    if count != len(folds) or len(identities) != 1:
        raise ValueError("expected one identical sentence encoder per fold")
    return EncodeOnceClassifier(folds, model.classes.copy(), model.cut, model.metadata.copy())


def answer(model: train.V4Classifier, texts: Sequence[str]) -> dict[str, np.ndarray]:
    """Keep full probabilities as well as the sidecar's three output arrays."""
    probabilities = model.probabilities(texts)
    scores = probabilities.max(axis=1)
    filed = scores >= model.cut
    topics = np.where(filed, model.classes[probabilities.argmax(axis=1)], train.UNSORTED)
    return {"probabilities": probabilities, "scores": scores,
            "topics": np.asarray(topics, dtype=str), "filed": filed}


def compare(left: dict[str, np.ndarray], right: dict[str, np.ndarray]) -> dict:
    if any(left[k].shape != right[k].shape for k in left):
        raise ValueError("answer shapes differ")
    finite = all(np.isfinite(item[k]).all() for item in (left, right)
                 for k in ("probabilities", "scores"))
    probability_gap = float(np.max(np.abs(left["probabilities"] - right["probabilities"])))
    score_gap = float(np.max(np.abs(left["scores"] - right["scores"])))
    topics = bool(np.array_equal(left["topics"], right["topics"]))
    filed = bool(np.array_equal(left["filed"], right["filed"]))
    return {"equal": finite and topics and filed and probability_gap <= TOLERANCE
            and score_gap <= TOLERANCE, "finite": finite,
            "topics_identical": topics, "filed_identical": filed,
            "max_probability_gap": probability_gap, "max_score_gap": score_gap}


def output_directory(path: Path) -> Path:
    path = path.resolve()
    if not path.is_relative_to(OUTPUT_ROOT.resolve()) or path == OUTPUT_ROOT.resolve():
        raise ValueError(f"output must be below {OUTPUT_ROOT}")
    if path.exists():
        raise FileExistsError(path)
    return path


def sample_inputs(source: Path, output: Path, *, count: int = STORIES,
                  expected_hash: str = INPUT_SHA256, population: int = 50_000) -> dict:
    if digest(source) != expected_hash:
        raise ValueError("frozen input hash differs")
    positions = set(random.Random(SEED).sample(range(population), count))
    selected, seen = [], set()
    with source.open(encoding="utf-8") as stream:
        for position, line in enumerate(stream):
            row = json.loads(line)
            if row["id"] in seen:
                raise ValueError("duplicate frozen story ID")
            seen.add(row["id"])
            if position in positions:
                selected.append({key: row[key] for key in ("id", "title", "summary", "content")})
    if len(seen) != population or len(selected) != count:
        raise ValueError("frozen input count differs")
    with output.open("x", encoding="utf-8") as stream:
        for row in selected:
            stream.write(json.dumps(row, ensure_ascii=True) + "\n")
    return {"population": population, "selected": count, "seed": SEED,
            "frozen_inputs_sha256": expected_hash, "sample_sha256": digest(output),
            "ids_sha256": hashlib.sha256(json.dumps([r["id"] for r in selected]).encode()).hexdigest()}


def request_plan(count: int = STORIES) -> list[list[dict]]:
    """1,000 different requests; reuse the exact batches answered in the serial runs."""
    requests = [{"batch": b, "start": start}
                for b in BATCHES if b != 1 for start in range(0, count, b)]
    singles = random.Random(SEED).sample(range(count), 1000 - len(requests))
    requests += [{"batch": 1, "start": start} for start in singles]
    random.Random(SEED).shuffle(requests)
    return [requests[t * 250:(t + 1) * 250] for t in range(4)]


def peak_memory() -> int:
    peak = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
    return peak if sys.platform == "darwin" else peak * 1024


def one_run(sample: Path, output: Path, variant: str, *, batch: int,
            concurrent: bool, references: Path | None = None) -> dict:
    """A child owns one model, one CPU thread, and either serial or four-thread requests."""
    import torch

    output = output_directory(output)
    output.mkdir(parents=True)
    torch.set_num_threads(1)
    torch.set_num_interop_threads(1)
    if train._EMBEDDINGS is not None:
        raise RuntimeError("the training-wide embedding cache must be disabled")
    model = load(MODEL)
    if not isinstance(model, train.V4Classifier) or len(model.folds) != 5:
        raise ValueError("expected the five-fold V4 model")
    if variant == "new":
        model = encode_once(model)
    adapter = SidecarModel(model)
    rows = [json.loads(line) for line in sample.read_text(encoding="utf-8").splitlines()]
    texts = [adapter.input_text(row["title"], row["summary"], row["content"]) for row in rows]
    with threadpool_limits(limits=1):
        answer(model, ["Warm-up article\nLoads the sentence encoder before the first request."])
        before = peak_memory()
        started = time.perf_counter()
        if not concurrent:
            chunks = [answer(model, texts[start:start + batch]) for start in range(0, len(texts), batch)]
            seconds = time.perf_counter() - started
            arrays = {key: np.concatenate([chunk[key] for chunk in chunks]) for key in chunks[0]}
            np.savez(output / "answers.npz", **arrays)
            checks = None
        else:
            if references is None:
                raise ValueError("concurrent run needs serial references")
            serial = {}
            for b in BATCHES:
                with np.load(references / f"{variant}-b{b}-r0/answers.npz", allow_pickle=False) as saved:
                    serial[b] = dict(saved)
            plan = request_plan(len(texts))
            barrier = threading.Barrier(4, timeout=60)

            def worker(requests: list[dict]) -> list[dict]:
                barrier.wait()
                checks = []
                for request in requests:
                    start, size = request["start"], request["batch"]
                    expected = {k: v[start:start + size] for k, v in serial[size].items()}
                    checks.append(compare(expected, answer(model, texts[start:start + size])))
                return checks

            started = time.perf_counter()
            with ThreadPoolExecutor(max_workers=4) as executor:
                by_thread = list(executor.map(worker, plan))
            seconds = time.perf_counter() - started
            checks = [check for thread in by_thread for check in thread]
            write_json(output / "checks.json", {"threads": by_thread, "requests": plan})
    result = {
        "variant": variant, "batch": None if concurrent else batch, "concurrent": concurrent,
        "seconds": seconds, "peak_memory_before": before, "peak_memory": peak_memory(),
        "memory_growth": peak_memory() - before, "cpu_threads": torch.get_num_threads(),
        "interop_threads": torch.get_num_interop_threads(), "request_threads": 4 if concurrent else 1,
        "requests": len(checks) if checks is not None else len(chunks),
        "all_concurrent_equal": all(c["equal"] for c in checks) if checks is not None else None,
        "max_concurrent_probability_gap": max(c["max_probability_gap"] for c in checks)
        if checks is not None else None,
        "sample_sha256": digest(sample), "bundle_sha256": digest(MODEL / "bundle.joblib"),
        "encoder": {"name": train.EMBEDDING_MODEL, "revision": train.EMBEDDING_REVISION},
        "output_sha256": digest(output / ("checks.json" if concurrent else "answers.npz")),
        **STARTUP,
    }
    write_json(output / "result.json", result)
    return result


def score_bar(runs: list[dict], equality: list[dict]) -> dict:
    memory = {}
    for mode in [*(f"b{b}" for b in BATCHES), "concurrent"]:
        group = [r for r in runs if ("concurrent" if r["concurrent"] else f"b{r['batch']}") == mode]
        peaks = {v: [r["peak_memory"] for r in group if r["variant"] == v] for v in ("old", "new")}
        memory[mode] = {
            "median": statistics.median(peaks["new"]) / statistics.median(peaks["old"]),
            "worst": max(peaks["new"]) / max(peaks["old"]),
            "median_peaks": {v: statistics.median(peaks[v]) for v in peaks},
            "worst_peaks": {v: max(peaks[v]) for v in peaks},
        }
    times = {v: statistics.median(r["seconds"] for r in runs
                                 if not r["concurrent"] and r["batch"] == 50 and r["variant"] == v)
             for v in ("old", "new")}
    same = bool(equality) and all(c["equal"] for c in equality)
    concurrent = [r for r in runs if r["concurrent"]]
    safe = len(concurrent) == 2 * RUNS and all(r["requests"] == 1000 and r["all_concurrent_equal"]
                                            for r in concurrent)
    speedup = times["old"] / times["new"]
    medians = all(v["median"] <= MAX_MEMORY for v in memory.values())
    worst = all(v["worst"] <= MAX_MEMORY for v in memory.values())
    non_memory = same and safe and speedup >= MIN_SPEEDUP
    return {
        "serial_equal": same, "concurrent_equal": safe, "tolerance": TOLERANCE,
        "batch50_median_seconds": times, "batch50_speedup": speedup, "min_speedup": MIN_SPEEDUP,
        "memory_ratios": memory, "max_memory_ratio": MAX_MEMORY,
        "met_on_medians": non_memory and medians, "met_on_worst_runs": non_memory and worst,
        "memory_basis": "unresolved: owner chose to report both before the run",
        "memory_verdict": "not met" if not (medians or worst) else "unresolved",
        "verdict": "not met" if not non_memory or not (medians or worst) else "unresolved",
    }


def trial(output: Path) -> dict:
    output = output_directory(output)
    if STARTUP["code_changed_since_commit"] is not False:
        raise RuntimeError("commit the code before running a trial")
    if subprocess.run(["git", "status", "--porcelain"], cwd=ML.parent, capture_output=True,
                      text=True, check=True).stdout.strip():
        raise RuntimeError("the trial needs a clean worktree")
    if output.name != STARTUP["commit"][:7]:
        raise ValueError("output directory must be named with the first seven commit characters")
    output.mkdir(parents=True)
    sample = output / "sample.jsonl"
    sampling = sample_inputs(INPUTS, sample)
    write_json(output / "requests.json", request_plan())
    environment = {**os.environ, "NEWS_ENV_FILE": "/nonexistent/x.env",
                   "HF_HUB_OFFLINE": "1", "TRANSFORMERS_OFFLINE": "1",
                   **{key: "1" for key in ("OMP_NUM_THREADS", "OPENBLAS_NUM_THREADS",
                                          "MKL_NUM_THREADS", "VECLIB_MAXIMUM_THREADS",
                                          "NUMEXPR_NUM_THREADS", "PYTHONHASHSEED")},
                   "TOKENIZERS_PARALLELISM": "false"}
    runs = []
    for batch in (*BATCHES, 0):
        for repeat in range(RUNS):
            for variant in (("old", "new") if repeat % 2 == 0 else ("new", "old")):
                name = f"{variant}-{'concurrent' if batch == 0 else f'b{batch}'}-r{repeat}"
                command = [sys.executable, str(HERE), "run", "--sample", str(sample),
                           "--output", str(output / name), "--variant", variant,
                           "--batch", str(batch or 1)]
                if batch == 0:
                    command += ["--concurrent", "--references", str(output)]
                completed = subprocess.run(command, env=environment, capture_output=True, text=True)
                if completed.returncode:
                    # Third-party exceptions could contain input text. Keep details private.
                    error = output / f"{name}.stderr.txt"
                    error.write_text(completed.stderr, encoding="utf-8")
                    raise RuntimeError(f"child failed: {name}; private details in {error}")
                run = read_json(output / name / "result.json")
                if (run["commit"] != STARTUP["commit"]
                        or run["trial_sha256"] != STARTUP["trial_sha256"]
                        or run["code_changed_since_commit"] is not False
                        or run["sample_sha256"] != sampling["sample_sha256"]):
                    raise RuntimeError(f"child provenance differs: {name}")
                runs.append(run)
                print(f"completed {name}", flush=True)
    equality = []
    for batch in BATCHES:
        with np.load(output / f"old-b{batch}-r0/answers.npz", allow_pickle=False) as saved:
            expected = dict(saved)
        for repeat in range(RUNS):
            for variant in ("old", "new"):
                with np.load(output / f"{variant}-b{batch}-r{repeat}/answers.npz",
                             allow_pickle=False) as saved:
                    equality.append({"batch": batch, "repeat": repeat, "variant": variant,
                                     **compare(expected, dict(saved))})
    result = {"sampling": sampling, "runs_each": RUNS, "runs": runs, "equality": equality,
              "bar": score_bar(runs, equality), "request_plan_sha256": digest(output / "requests.json"),
              "limits": [
                  "One macOS arm64 machine; no built classifier image or amd64 measurement.",
                  "Local scikit-learn 1.9.1, numpy 2.5.5, transformers 5.24.0; image pins "
                  "1.9.0, 2.5.2, 5.24.1. The bundle was saved with scikit-learn 1.9.0.",
                  "Model load, private model copy and warm-up are excluded from time, included in peak RSS.",
                  "Classifier computation only: no HTTP, cleaning, database or production parity claim.",
                  "No grades or labels; no statistical intervals for these timings.",
                  "Concurrent request mix: 740 single-story, 200 ten-story, 40 fifty-story, 20 hundred-story.",
                  "Memory basis left unresolved by the owner before the trial.",
              ], **STARTUP}
    write_json(output / "result.json", result)
    return result


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command", choices=("trial", "run"))
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--sample", type=Path)
    parser.add_argument("--variant", choices=("old", "new"))
    parser.add_argument("--batch", type=int, choices=BATCHES, default=50)
    parser.add_argument("--concurrent", action="store_true")
    parser.add_argument("--references", type=Path)
    args = parser.parse_args()
    if args.command == "trial":
        result = trial(args.output)
        print(json.dumps(result["bar"], indent=2))
    else:
        if args.sample is None or args.variant is None:
            parser.error("run needs --sample and --variant")
        one_run(args.sample, args.output, args.variant, batch=args.batch,
                concurrent=args.concurrent, references=args.references)


if __name__ == "__main__":
    main()
