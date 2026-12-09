"""Made-up full-size rehearsal and targeted test mutations. Never reads the real dataset.

Run with NEWS_ENV_FILE=/nonexistent/x.env and uv run --no-sync python
poc/poc4_development.py rehearse|mutations --output artifacts/poc/poc-4/<commit>/<name>.json.
Only the synthetic rehearsal and temporary mutant copies use /tmp; they are deleted on exit.
"""

from __future__ import annotations

import argparse
import ast
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
import xml.etree.ElementTree as ET
from pathlib import Path

import numpy as np
from scipy import sparse
from sklearn.preprocessing import normalize
from threadpoolctl import threadpool_limits

ML = Path(__file__).resolve().parents[1]


def synthetic_snapshot(root: Path, *, articles: int = 30_000, training: int = 1401,
                       protected: int = 336) -> tuple[Path, Path]:
    from newsrec.data import digest, write_json
    root.mkdir(parents=True)
    snapshot = root / "made-up-snapshot"
    snapshot.mkdir()
    rng = np.random.default_rng(20261207)
    rows = [{"id": f"fiction-{i}", "publisher": f"publisher-{i % 19}",
             "display_text": "Made-up rehearsal text.", "display_kind": "Excerpt", "text_kind": "body"}
            for i in range(articles)]
    with (snapshot / "documents.jsonl").open("x", encoding="utf-8") as stream:
        for row in rows:
            stream.write(json.dumps(row) + "\n")
    write_json(snapshot / "manifest.json", {"snapshot_id": "made-up-snapshot", "articles": articles,
               "documents_sha256": digest(snapshot / "documents.jsonl")})
    for name, width in (("svd", 256), ("neural", 64)):
        vectors = rng.normal(scale=.02, size=(articles, width)).astype(np.float32)
        vectors[np.arange(articles), np.arange(articles) % 4] += 1
        np.save(snapshot / f"{name}.npy", normalize(vectors), allow_pickle=False)
    columns = np.column_stack((np.arange(articles) % 4, rng.integers(4, 25_000, size=(articles, 64))))
    values = np.column_stack((np.ones(articles), rng.uniform(0, .02, size=(articles, 64)))).astype(np.float32)
    tfidf = normalize(sparse.csr_matrix((values.ravel(), (np.repeat(np.arange(articles), 65), columns.ravel())),
                                      shape=(articles, 25_000)))
    sparse.save_npz(snapshot / "tfidf.npz", tfidf)
    write_json(snapshot / "groups.json", [f"group-{i}" for i in range(articles)])
    write_json(snapshot / "topics.json", [])
    np.save(snapshot / "assignments.npy", np.zeros(articles, dtype=np.int32), allow_pickle=False)
    names = ("documents.jsonl", "groups.json", "topics.json", "assignments.npy",
             "tfidf.npz", "svd.npy", "neural.npy")
    write_json(snapshot / "training.json", {"artifacts": {name: digest(snapshot / name) for name in names}})
    labels = root / "made-up-labels.jsonl"
    with labels.open("x", encoding="utf-8") as stream:
        for i in range(training):
            row = {"article_id": f"fiction-{i}", "topic": str(i % 4), "split": "train"}
            if i == 0:
                row["aliases"] = [f"fiction-{training}"]
            stream.write(json.dumps(row) + "\n")
        for i in range(protected):
            stream.write(json.dumps({"article_id": f"fiction-{training + 1 + i}", "split": "test"}) + "\n")
    return snapshot, labels


def rehearse() -> dict:
    import poc4_profiles as trial
    started = time.perf_counter()
    with tempfile.TemporaryDirectory(prefix="newsbot-poc4-rehearsal-", dir="/tmp") as name:
        root = Path(name)
        snapshot, labels = synthetic_snapshot(root / "inputs")
        program = (
            "import sys; from pathlib import Path; import poc4_profiles as p; "
            "from threadpoolctl import threadpool_limits; "
            "p.OUTPUT_ROOT=Path(sys.argv[1]); "
            "phase=sys.argv[4]; "
            "out=p.OUTPUT_ROOT/p.STARTUP['commit'][:7]; "
            "p.ensure_clean=lambda:None; "
            "\nwith p.offline(),threadpool_limits(limits=p.THREADS):\n"
            " r=p.freeze(Path(sys.argv[2]),Path(sys.argv[3]),out/'freeze') if phase=='freeze' "
            "else p.run_phase(phase,out/'freeze',out/phase)\n"
        )
        for phase in ("freeze", "tune", "check"):
            completed = subprocess.run(
                [sys.executable, "-c", program, str(root / "outputs"), str(snapshot), str(labels), phase],
                cwd=ML / "poc", env={**os.environ, "NEWS_ENV_FILE": "/nonexistent/x.env"},
                capture_output=True, text=True)
            if completed.returncode:
                raise RuntimeError(f"synthetic {phase} failed:\n{completed.stderr[-5000:]}")
        folder = root / "outputs" / trial.STARTUP["commit"][:7]
        frozen = json.loads((folder / "freeze/freeze.json").read_text())
        tuned = json.loads((folder / "tune/result.json").read_text())
        checked = json.loads((folder / "check/result.json").read_text())
        result = {"synthetic": True, "articles": frozen["details"]["snapshot_articles"],
                  "eligible": frozen["details"]["eligible"], "profiles": 2 * len(trial.TYPES) * trial.PER_HALF,
                  "cuts": len(trial.CUTS), "draws": trial.DRAWS, "separate_phase_processes": 3,
                  "whole_snapshot_equalities": tuned["equalities"]["whole_snapshot"] + checked["equalities"]["whole_snapshot"],
                  "chosen_cut": tuned["chosen_cut"], "elapsed_seconds": time.perf_counter() - started}
    result["temporary_files_removed"] = not root.exists()
    return result


MUTATIONS = {
    "test_training_topics_never_access_test_topics":
        ('if row["split"] != "train":', 'if False:'),
    "test_pool_deduplicates_aliases_and_excludes_protected_groups_and_features":
        ("if group in protected_groups:", "if False:"),
    "test_pool_ranking_matches_index_with_ties_caps_groups_and_nonpositive_scores":
        ('ranking = np.argsort(-scores, kind="stable")', 'ranking = np.argsort(scores, kind="stable")'),
    "test_publisher_cap_is_global_then_relaxed_and_interleaving_removes_repeats":
        ("for cap in (max(2, limit // 3), limit):", "for cap in (1,):"),
    "test_average_cosine_clustering_and_group_order_use_saved_width":
        ('return linkage(distances, method="average")', 'return linkage(distances, method="single")'),
    "test_sampling_is_reproducible_group_disjoint_and_has_exact_shapes":
        ("halves, details = split_groups(pool, rng)", "halves, details = split_groups(pool, rng)\n    halves[1] = halves[0]"),
    "test_metrics_handle_missing_results_single_topics_and_three_singletons":
        ("sum(topic in wanted for topic in found) / LIMIT", "sum(topic in wanted for topic in found) / len(found)"),
    "test_gate_has_33_separate_checks_and_requires_positive_paired_gain":
        ('entry["interval"][0] > 0', 'entry["interval"][0] >= 0'),
    "test_cut_selection_obeys_fixed_checks_worst_gain_and_largest_cut":
        ('return gate(summary)["fixed_met"], worst, float(cut)', 'return float(cut), worst, gate(summary)["fixed_met"]'),
    "test_bootstrap_uses_shared_group_multiplicity_and_is_paired":
        ('contribution[where[group], 0] += 1 / len(group_lists[i])',
         'contribution[where[group], 0] += 2 / len(group_lists[i])'),
    "test_private_output_guards_escape_commit_symlink_and_overwrite":
        ('path, root = path.resolve(), OUTPUT_ROOT.resolve()', 'path, root = path.absolute(), OUTPUT_ROOT.absolute()'),
    "test_env_and_offline_guards_refuse_connections_and_existing_env":
        ('patch.object(socket, "create_connection", refuse)', 'patch.object(socket, "create_connection", lambda *a, **k: None)'),
    "test_one_group_lists_are_equal_and_whole_snapshot_parity_is_asserted":
        ('if full.today(liked, method) != expected:', 'if False:'),
    "test_frozen_hashes_and_startup_changes_are_rejected":
        ('if digest(source / name) != expected:', 'if False:'),
    "test_check_requires_saved_cut_and_tuning_cannot_repeat":
        ('raise ValueError("check requires the saved chosen cut")', 'return {"cut": 0.5}'),
    "test_clean_tree_guard_checks_startup_and_current_commit":
        ('def ensure_clean() -> None:\n', 'def ensure_clean() -> None:\n    return\n'),
    "test_frozen_case_change_blocks_both_tune_and_check":
        ('if digest(source / name) != expected:', 'if False:'),
    "test_full_lifecycle_saves_cut_before_check_and_cannot_run_twice":
        ('save(source / f"{phase}.started.json",\n'
         '         {"output": str(output), "freeze_sha256": digest(source / "freeze.json"), "cut_sha256": cut_hash})',
         'pass'),
}


def mutations() -> dict:
    test_path = ML / "tests/newsmlv2/test_poc_profiles.py"
    tests = {node.name for node in ast.walk(ast.parse(test_path.read_text()))
             if isinstance(node, ast.FunctionDef) and node.name.startswith("test_")}
    if tests != MUTATIONS.keys():
        raise RuntimeError("every new test must have exactly one targeted mutation")
    source = (ML / "poc/poc4_profiles.py").read_text()
    records = []
    with tempfile.TemporaryDirectory(prefix="newsbot-poc4-mutations-", dir="/tmp") as name:
        root = Path(name) / "ml"
        (root / "poc").mkdir(parents=True)
        (root / "tests/newsmlv2").mkdir(parents=True)
        for relative in ("poc/harness.py", "poc/poc3_clusters.py", "poc/poc4_verify.py",
                         "poc/poc4_development.py", "uv.lock", "tests/newsmlv2/test_poc_profiles.py"):
            shutil.copyfile(ML / relative, root / relative)
        for relative in ("src/newsrec/index.py", "src/newsrec/data.py"):
            (root / relative).parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(ML / relative, root / relative)
        environment = {**os.environ, "NEWS_ENV_FILE": "/nonexistent/x.env",
                       "PYTHONPATH": str(ML / "src"), "PYTHONDONTWRITEBYTECODE": "1"}
        mutant_path = root / "poc/poc4_profiles.py"
        command = [sys.executable, "-m", "pytest", "-c", str(ML / "pyproject.toml"),
                   str(root / "tests/newsmlv2/test_poc_profiles.py"), "--tb=no", "-q",
                   f"--junitxml={root / 'mutation-result.xml'}"]
        shutil.copyfile(ML / "tests/newsmlv2/conftest.py", root / "tests/newsmlv2/conftest.py")
        for test, (old, new) in MUTATIONS.items():
            if old not in source:
                raise RuntimeError(f"mutation anchor missing: {test}")
            mutant_path.write_text(source.replace(old, new, 1))
            completed = subprocess.run([*command, "-k", test], cwd=ML, env=environment,
                                       capture_output=True, text=True)
            result_path = root / "mutation-result.xml"
            suites = list(ET.parse(result_path).getroot().iter("testsuite")) if result_path.exists() else []
            failures = sum(int(suite.get("failures", "0")) for suite in suites)
            errors = sum(int(suite.get("errors", "0")) for suite in suites)
            selected = sum(int(suite.get("tests", "0")) for suite in suites)
            if completed.returncode != 1 or (failures, errors, selected) != (1, 0, 1):
                raise RuntimeError(f"mutation was not caught by {test}:\n{completed.stdout[-1500:]}\n{completed.stderr[-1500:]}")
            records.append({"test": test, "mutation_caught": True})
    return {"tests": len(records), "caught": len(records), "records": records,
            "temporary_files_removed": not Path(name).exists()}


def main() -> None:
    import poc4_profiles as trial
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command", choices=("rehearse", "mutations"))
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    trial.require_no_env_file()
    output = trial.output_directory(args.output)
    with trial.offline(), threadpool_limits(limits=trial.THREADS):
        result = rehearse() if args.command == "rehearse" else mutations()
    output.parent.mkdir(parents=True, exist_ok=True)
    trial.save(output, {**result, "startup": trial.STARTUP})
    print(json.dumps({key: value for key, value in result.items() if key != "records"}))


if __name__ == "__main__":
    main()
