"""Made-up full-size rehearsal, largest-piece stress run and targeted test mutations for POC.5 Trial A.
Never reads the real dataset.

Run with NEWS_ENV_FILE=/nonexistent/x.env and uv run --no-sync python
poc/poc5_development.py rehearse|mutations|stress --output artifacts/poc/poc-5/<commit>/<name>.json.
Only the synthetic rehearsal and the temporary mutant copies use /tmp; both are deleted on exit. The stress run
holds one made-up 20,000-story piece in memory and writes nothing else.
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
from datetime import UTC, datetime, timedelta
from pathlib import Path
from unittest.mock import patch

import numpy as np
from threadpoolctl import threadpool_limits

ML = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(Path(__file__).resolve().parent))
BASE = datetime(2026, 11, 20, tzinfo=UTC)


def synthetic_snapshot(root: Path, *, articles: int = 50_000) -> Path:
    """A made-up snapshot at real size: events, recurring posts, twins, unverified dates, empty stories."""
    from newsrec.data import digest, write_json
    rng = np.random.default_rng(20261207)
    snapshot = root / "made-up-snapshot"
    snapshot.mkdir(parents=True)
    common = [f"common{n}" for n in range(3000)]
    rare = [f"term{n}" for n in range(60_000)]
    weights = 1 / np.arange(1, len(common) + 1)
    weights /= weights.sum()
    events = max(articles // 8, 10)
    core = [rng.choice(rare, size=40, replace=False).tolist() for _ in range(events)]
    event_time = rng.uniform(0, 14 * 24, size=events)
    rows = []
    for number in range(articles):
        event = int(rng.integers(0, events))
        kind = rng.random()
        words = [w for w in core[event] if rng.random() < rng.uniform(0.6, 0.95)]
        words += rng.choice(common, size=int(rng.integers(30, 70)), p=weights).tolist()
        title = core[event][:8] if rng.random() < 0.6 else rng.choice(rare, size=8).tolist()
        publisher = f"publisher-{int(rng.integers(0, 60))}"
        hours = float(event_time[event] + rng.uniform(0, 30))
        if kind < 0.02:  # a daily post by one publisher, almost the same every day
            event, publisher = event % 50, f"publisher-{event % 50}"
            words, hours = core[event] + ["daily", "gold", "rate"], float(rng.integers(0, 14)) * 24 + 8
        if kind > 0.998:
            words = ["the", "and", "of", "to"]
        rng.shuffle(words)
        published = BASE + timedelta(hours=hours)
        rows.append({"title": " ".join(title), "text": " ".join(words), "publisher": publisher,
                     "published_at": published.isoformat() if rng.random() > 0.005 else None,
                     "date_verified": bool(rng.random() > 0.03)})
    for number in range(0, articles // 200):
        rows[number * 200 + 1]["text"] = rows[number * 200]["text"]
    documents = []
    for number, row in enumerate(rows):
        documents.append({"id": f"fiction-{number:05d}", **row, "normalized_url": f"https://example.test/{number}",
                          "content_hash": f"hash-{number if number % 400 else number - 1}"})
    with (snapshot / "documents.jsonl").open("x", encoding="utf-8") as stream:
        for row in documents:
            stream.write(json.dumps(row) + "\n")
    write_json(snapshot / "manifest.json", {"snapshot_id": snapshot.name, "articles": articles,
                                            "documents_sha256": digest(snapshot / "documents.jsonl")})
    return snapshot


CHILD = (
    "import sys; from pathlib import Path; import poc5_events as p\n"
    "p.OUTPUT_ROOT = Path(sys.argv[1]); p.RUNS = int(sys.argv[2]); p.ensure_clean = lambda: None\n"
    "p.STARTUP['code_changed_since_commit'] = False\n"
    "from threadpoolctl import threadpool_limits\n"
    "with p.offline(), threadpool_limits(limits=p.THREADS):\n"
    "    p.run_step(Path(sys.argv[3]), Path(sys.argv[4]), sys.argv[5], int(sys.argv[6]), expected_sha256=None)\n"
)


def rehearse(articles: int = 50_000, runs: int = 1) -> dict:
    import poc5_events as p
    import poc5_verify as v
    from newsrec.data import write_json
    from poc1_groups import story_groups_fast
    started = time.perf_counter()
    load_before = list(os.getloadavg())
    with tempfile.TemporaryDirectory(prefix="newsbot-poc5-rehearsal-", dir="/tmp") as name:
        root = Path(name)
        snapshot = synthetic_snapshot(root / "inputs", articles=articles)
        rows = p.read_rows(snapshot)
        matrix = p.harness.grouping_matrix(rows)
        write_json(snapshot / "groups.json", story_groups_fast(rows, matrix))
        del rows, matrix
        outputs = root / "outputs"
        output = outputs / p.STARTUP["commit"][:7] / "trial"

        def spawn(snapshot_path, folder, step, repeat):
            completed = subprocess.run(
                [sys.executable, "-c", CHILD, str(outputs), str(runs), str(snapshot_path), str(folder), step, str(repeat)],
                cwd=ML / "poc", env={**os.environ, "NEWS_ENV_FILE": "/nonexistent/x.env"}, capture_output=True, text=True)
            if completed.returncode:
                raise RuntimeError(f"synthetic {step} failed:\n{completed.stderr[-4000:]}")

        with (patch.object(p, "OUTPUT_ROOT", outputs), patch.object(p, "RUNS", runs),
              patch.object(p, "ensure_clean", lambda: None), patch.dict(p.STARTUP, {"code_changed_since_commit": False})):
            result = p.trial(snapshot, output, spawn=spawn, expected_sha256=None)
            summary = {"synthetic": True, "articles": articles, "runs_each": runs, "load_average_before": load_before,
                       "selected": result["selection"]["selected"], "outcome": result["selection"]["outcome"],
                       "pair_counts": result["pairs"]["counts"], "exclusions": result["inputs"]["exclusions"],
                       "pair_build_seconds": result["pairs"]["seconds"]["median"],
                       "pair_build_peak_mb": result["pairs"]["peak_memory_bytes"]["median"] / 1e6,
                       "today": {key: result["today"][key] for key in ("groups", "grouped_stories", "largest_group")},
                       "today_seconds": result["today"]["seconds"]["median"],
                       "rules": {rule: {"status": entry["status"], "seconds": entry["seconds"]["median"],
                                        "peak_mb": entry["peak_memory_bytes"]["median"] / 1e6,
                                        **{key: entry.get(key) for key in ("groups", "grouped_stories", "largest_group")},
                                        "details": entry["details"]}
                                 for rule, entry in result["arms"].items()}}
            if result["selection"]["selected"]:
                manifest = p.freeze(output, snapshot, expected_sha256=None)
                p.frozen_populations(output)
                summary["frozen"] = {key: manifest[key] for key in
                                     ("rule", "candidate_pairs", "cogrouped_pairs", "separated_pairs")}
            checked = time.perf_counter()
            report = v.recalculate(output, snapshot)
            summary["verifier_seconds"] = time.perf_counter() - checked
            summary["verified"] = bool(report["verified"])
            summary["verifier_linkage"] = {rule: entry.get("linkage_properties") for rule, entry in report["rules"].items()
                                           if rule.startswith("linkage")}
    summary["temporary_files_removed"] = not root.exists()
    summary["elapsed_seconds"] = time.perf_counter() - started
    return summary


def stress() -> dict:
    """The largest piece the trial accepts, made up: one chain of MAX_PIECE stories through exact average linkage."""
    import poc5_events as p
    from scipy import sparse
    from sklearn.preprocessing import normalize
    size, features, per_story = p.MAX_PIECE, 3_000, 20
    load_before = list(os.getloadavg())
    rng = np.random.default_rng(p.SEED)
    rows = [{"id": f"x{n:05}", "title": "made up", "publisher": f"P{n % 9}", "date_verified": True,
             "published_at": (BASE + timedelta(minutes=int(minutes))).isoformat()}
            for n, minutes in enumerate(rng.integers(0, 2_400, size))]
    columns = rng.integers(0, features, size=(size, per_story))
    values = rng.random((size, per_story)) + 0.1
    matrix = sparse.csr_matrix((values.ravel(), columns.ravel(), np.arange(0, size * per_story + 1, per_story)),
                               shape=(size, features))
    matrix.sum_duplicates()
    matrix = normalize(matrix).astype(np.float32).tocsr()
    stories = p.build_stories(rows, matrix)
    left = np.arange(size - 1, dtype=np.int32)
    outcome, seconds, before = p.timed(lambda: p.average_linkage(
        matrix, stories, left, left + 1, np.full(size - 1, 0.9, dtype=np.float32), 0.5))
    return {"synthetic": True, "stories": size, "chain_edges": size - 1, "bound": p.MAX_PIECE, "status": outcome["status"],
            "load_average_before": load_before,
            "details": outcome["details"], "groups": int(len(set(outcome["rep"].tolist()))), "seconds": seconds,
            "peak_memory_bytes": p.peak_memory(), "peak_memory_before_bytes": before}


MUTATIONS = {
    "test_candidate_pairs_are_unique_sorted_batch_independent_and_stage_counts_add_up":
        ("events", "upper = right > left", "upper = right >= left"),
    "test_window_and_guard_edges_match_production_on_exact_boundaries":
        ("events", "inside = np.abs(stories.times[left] - stories.times[right]) <= WINDOW_US",
         "inside = np.abs(stories.times[left] - stories.times[right]) < WINDOW_US"),
    "test_vector_pair_test_matches_the_scalar_guard_on_boundary_rich_sets":
        ("events", "((stories.publisher[left] == stories.publisher[right]) & (gap > GUARD_US))",
         "((stories.publisher[left] == stories.publisher[right]) & (gap >= GUARD_US))"),
    "test_unverified_missing_naive_and_featureless_stories_are_excluded_and_counted":
        ("events", 'if row.get("date_verified") is True:', "if True:"),
    "test_cut_equality_counts_as_alike_for_the_candidate_floor":
        ("events", "wide = score.astype(np.float64) >= floor", "wide = score.astype(np.float64) > floor"),
    "test_average_linkage_joins_a_pair_exactly_at_the_cut_and_not_the_next_float_below_it":
        ("events", "keep = sim.astype(np.float64) >= cut\n    ei, ej = ei[keep].astype(np.int64), ej[keep].astype(np.int64)",
         "keep = sim.astype(np.float64) > cut\n    ei, ej = ei[keep].astype(np.int64), ej[keep].astype(np.int64)"),
    "test_dbscan_joins_a_pair_exactly_at_the_cut_and_not_the_next_float_below_it":
        ("events", "keep = sim.astype(np.float64) >= cut\n    i, j = ei[keep].astype(np.int64), ej[keep].astype(np.int64)",
         "keep = sim.astype(np.float64) > cut\n    i, j = ei[keep].astype(np.int64), ej[keep].astype(np.int64)"),
    "test_edge_counts_at_the_cuts_count_a_pair_exactly_at_the_cut":
        ("events", "int((sim.astype(np.float64) >= cut).sum())", "int((sim.astype(np.float64) > cut).sum())"),
    "test_scan_counts_todays_funnel_with_the_production_comparison":
        ("events", "near = ~(score < np.float32(TODAY_CUT))", "near = score > np.float32(TODAY_CUT)"),
    "test_average_linkage_splits_a_chain_that_single_link_would_join":
        ("events", 'linkage(piece_distances(members, matrix, stories), method="average")',
         'linkage(piece_distances(members, matrix, stories), method="single")'),
    "test_equal_merge_distances_follow_scipy_order_with_stories_in_snapshot_order":
        ("events", "members = order[starts[piece]:starts[piece + 1]]", "members = order[starts[piece]:starts[piece + 1]][::-1]"),
    "test_forbidden_pairs_never_share_a_linkage_group_but_dbscan_can_chain_past_them":
        ("events", "FORBIDDEN_DISTANCE = 1e9", "FORBIDDEN_DISTANCE = 1.0"),
    "test_a_piece_above_the_bound_is_refused_not_approximated":
        ("events", 'if details["largest_piece"] > max_piece:', "if False:"),
    "test_audit_catches_a_vector_test_that_differs_from_the_guard":
        ("events", "if forbidden != scalar:", "if False:"),
    "test_piece_distances_forbid_exactly_the_pairs_production_forbids_in_every_block": [
        ("events", "(gap > WINDOW_US) | ((publisher[r + 1:] == publisher[r]) & (gap > GUARD_US))",
         "(gap > WINDOW_US) | ((publisher[r + 1:] == publisher[r]) & (gap >= GUARD_US))"),
        ("events", "distance[(gap > WINDOW_US) |", "distance[(gap >= WINDOW_US) |"),
        ("events", "(publisher[r + 1:] == publisher[r]) & (gap > GUARD_US)", "(publisher[r + 1:] != publisher[r]) & (gap > GUARD_US)"),
    ],
    "test_piecewise_average_linkage_equals_whole_matrix_average_linkage_with_forbidden_pairs": [
        ("events", "rep[members] = members[canonical(merged)]", "rep[members] = canonical(merged)"),
        ("events", "pieces = np.flatnonzero(sizes >= 2)", "pieces = np.flatnonzero(sizes >= 3)"),
    ],
    "test_dbscan_keeps_zero_distance_neighbours_and_clips_rounding_above_one":
        ("events", "graph = sparse.csr_matrix((data, columns, indptr), shape=(n, n))",
         "graph = sparse.csr_matrix((data, columns, indptr), shape=(n, n))\n    graph.eliminate_zeros()"),
    "test_dbscan_noise_stays_alone_and_a_story_counts_itself":
        ("events", "labels[noise] = n + np.flatnonzero(noise)", "labels[noise] = n"),
    "test_dbscan_matches_a_reference_and_a_border_story_joins_the_first_cluster_in_snapshot_order":
        ("events", "eps=1.0 - cut", "eps=1.0 - cut - 0.1"),
    "test_rules_without_any_pair_leave_every_story_alone":
        ("events", "np.cumsum(np.bincount(rows, minlength=n), out=indptr[1:])", "np.cumsum(np.bincount(rows), out=indptr[1:])"),
    "test_arms_use_three_as_min_samples_and_dispatch_by_name":
        ("events", "MAX_PIECE, MAX_GROUP, MIN_SAMPLES = 20_000, 30, 3", "MAX_PIECE, MAX_GROUP, MIN_SAMPLES = 20_000, 30, 2"),
    "test_distinct_publishers_not_article_count":
        ("events", "keys = np.unique(rep[wide]", "keys = (rep[wide]"),
    "test_group_metrics_report_groups_grouped_stories_largest_group_and_size_table":
        ("events", '"grouped_stories": int(sizes[sizes >= 2].sum())', '"grouped_stories": int(sizes[sizes >= 1].sum())'),
    "test_kept_from_today_counts_pairs_stories_and_whole_groups":
        ("events", '"pairs_kept_together": int((counts * (counts - 1) // 2).sum())', '"pairs_kept_together": int(counts.sum())'),
    "test_forbidden_report_counts_groups_and_pairs_and_skips_excluded_stories":
        ("events", "usable = members[stories.eligible[members]]", "usable = members"),
    "test_group_lists_keep_membership_when_ids_are_normalized":
        ("events", "return first[inverse.reshape(-1)].astype(np.int64)", "return inverse.reshape(-1).astype(np.int64)"),
    "test_selection_takes_the_loosest_eligible_cut_linkage_first_and_has_no_fallback":
        ("events", 'elif entry["largest_group"] > MAX_GROUP:', 'elif entry["largest_group"] >= MAX_GROUP:'),
    "test_frozen_populations_hold_pairs_below_the_cut_and_the_compared_but_separated_pairs":
        ("events", "left, right, sim = left[order], right[order], sim[order]",
         "left, right, sim = left[order], right[order], sim[order]\n    keep = sim >= FLOOR\n    left, right, sim = left[keep], right[keep], sim[keep]"),
    "test_trial_scores_every_rule_saves_the_selection_and_freezes_the_populations":
        ("events", 'save(output / "selection.json", result["selection"])', 'save(output / "selection.json", {})'),
    "test_today_arm_is_production_story_groups_and_must_reproduce_the_saved_groups":
        ("events", 'or groups != read_json(snapshot / "groups.json")', "or False"),
    "test_overwritten_evidence_and_second_runs_are_refused":
        ("events", 'with path.open("x", encoding="utf-8") as stream:', 'with path.open("w", encoding="utf-8") as stream:'),
    "test_modified_inputs_are_refused":
        ("events", 'if matrix.dtype != np.float32 or matrix_sha256(matrix) != inputs["matrix_sha256"]:',
         "if matrix.dtype != np.float32:"),
    "test_saved_candidate_pairs_must_match_their_recorded_hash":
        ("events", 'if pairs_sha256(arrays["i"], arrays["j"], arrays["sim"]) != recorded or expected not in (None, recorded):', "if False:"),
    "test_saved_selection_cannot_change":
        ("events", 'if (digest(source / "selection.json") != result["selection_file_sha256"] or selection != result["selection"]',
         'if (False or selection != result["selection"]'),
    "test_nothing_is_frozen_when_no_rule_is_eligible":
        ("events", 'raise RuntimeError("no rule is eligible: nothing is frozen and no fallback is chosen")',
         'selection = {**selection, "selected": "linkage-0.5"}'),
    "test_frozen_files_cannot_be_changed_or_overwritten":
        ("events", "if digest(frozen / name) != expected:", "if False:"),
    "test_scoring_refuses_runs_from_other_code_or_with_changed_groups_or_a_changed_today_arm":
        ("events", "def load_rule(name: str, runs: list[dict]) -> dict:\n        check_children(runs, reference, inputs)",
         "def load_rule(name: str, runs: list[dict]) -> dict:\n        pass"),
    "test_scoring_refuses_other_pairs_other_status_uncommitted_code_other_inputs_and_other_exclusions": [
        ("events", 'raise RuntimeError("the candidate pairs differ between runs")', "pass"),
        ("events", 'raise RuntimeError(f"{name}: a run used other candidate pairs")', "pass"),
        ("events", 'if len({run["status"] for run in runs}) != 1:', "if False:"),
        ("events", 'if run["startup"].get("code_changed_since_commit") is not False:', "if False:"),
        ("events", 'if run["inputs"] != inputs:', "if False:"),
        ("events", 'if exclusion_counts(stories) != inputs["exclusions"]:', "if False:"),
    ],
    "test_a_failing_child_stops_the_trial_and_its_log_needs_a_new_private_path": [
        ("events", "if completed.returncode:", "if False:"),
        ("events", 'log = output_directory(output / f"{step}-r{repeat}.stderr.txt")',
         'log = output / f"{step}-r{repeat}.stderr.txt"'),
    ],
    "test_private_output_guards_escape_commit_symlink_and_overwrite":
        ("events", "path, root = path.resolve(), OUTPUT_ROOT.resolve()", "path, root = path.absolute(), OUTPUT_ROOT.absolute()"),
    "test_an_existing_env_file_setting_is_refused":
        ("events", 'if value != "/nonexistent/x.env" or Path(value).exists():', "if False:"),
    "test_offline_refuses_create_connection":
        ("events", 'patch.object(socket, "create_connection", refuse)', 'patch.object(socket, "create_connection", lambda *a, **k: None)'),
    "test_offline_refuses_a_plain_socket_connect":
        ("events", 'patch.object(socket.socket, "connect", refuse)', 'patch.object(socket.socket, "connect", lambda *a, **k: None)'),
    "test_offline_refuses_a_socket_connect_ex":
        ("events", 'patch.object(socket.socket, "connect_ex", refuse)', 'patch.object(socket.socket, "connect_ex", lambda *a, **k: None)'),
    "test_clean_tree_guard_checks_startup_and_current_commit":
        ("events", "def ensure_clean() -> None:\n", "def ensure_clean() -> None:\n    return\n"),
    "test_the_acceptance_seed_is_refused":
        ("events", "if SEED == ACCEPTANCE_SEED:", "if False:"),
    "test_hashes_are_canonical_and_detect_changes":
        ("events", "canonical.sort_indices()", "pass"),
    "test_independent_verifier_agrees_with_the_trial_including_the_frozen_evidence": [
        ("verify", "wide = score.astype(np.float64) >= 0.5", "wide = score.astype(np.float64) >= 0.6"),
        ("verify", "adjacent = {tuple(sorted(pair)) for pair in zip(first[apart].tolist(), second[apart].tolist(), strict=True)}",
         "adjacent = set()"),
        ("verify", "Today's grouped pairs not kept by {name}", "Pairs from today not kept by {name}"),
        ("verify", '"| Rule | Groups of 2 | Groups of 3 |', '"| Rule | Groups of two | Groups of 3 |'),
        ("verify", "        lines += final_rows(report[\"final\"])", "        pass"),
        ("verify", 'expect("frozen manifest inputs", manifest["inputs"], read(root / "result.json")["inputs"])', "pass"),
    ],
    "test_verifier_reads_the_pytest_summary_counts": [
        ("verify", 'if re.search(r"\\d+ (passed|failed|error)", line)][-1]', 'if re.search(r"\\d+ (passed|failed|error)", line)][0]'),
        ("verify", 'counts[word.rstrip("s") if word.startswith("error") else word] = int(number)',
         "counts[word] = int(number)"),
    ],
    "test_verifier_reads_back_the_final_checks_from_saved_files_and_git": [
        ("verify", "{stress['peak_bytes'] / 1e9:.2f} GB", "{stress['peak_bytes'] / 1e6:.2f} GB"),
        ('verify', '"minutes": rehearsal["elapsed_seconds"] / 60', '"minutes": rehearsal["elapsed_seconds"] / 6'),
        ("verify", 'tests = len(re.findall(r"^def test_", blobs[REVIEWED_CODE[-1]].decode(), flags=re.MULTILINE))',
         'tests = len(re.findall(r"^def test_", blobs[REVIEWED_CODE[-1]].decode(), flags=re.MULTILINE)) - 1'),
    ],
    "test_verifier_refuses_final_checks_that_do_not_add_up": [
        ("verify", "if len(commit) != 40 or folder.name != commit[:7]:", "if False:"),
        ("verify", "if blob is None or blob != file(measured, path):", "if False:"),
        ("verify", 'if changed(BASE_COMMIT, commit, ("ml/src", "ml/pyproject.toml", "ml/uv.lock")) != []:', "if False:"),
        ("verify", "if any(blob is None for blob in blobs.values()):", "if False:"),
        ("verify", 'mutations["only"] is not None or ', ""),
        ("verify", 'or mutations["tests_mutated"] != tests', ""),
        ("verify", 'or mutations["caught"] != mutations["mutations"]', ""),
        ("verify", 'or not all(record["mutation_caught"] for record in mutations["records"])', ""),
        ("verify", 'if log["failed"] or log["error"] or log["skipped"] != before["skipped"]', 'if log["error"] or log["skipped"] != before["skipped"]'),
        ("verify", 'if log["failed"] or log["error"] or log["skipped"] != before["skipped"]', 'if log["failed"] or log["skipped"] != before["skipped"]'),
        ("verify", 'or log["skipped"] != before["skipped"] \\', "\\"),
        ("verify", 'or log["passed"] - before["passed"] != tests - earlier_tests:', ":"),
        ("verify", 'raise AssertionError("the rehearsal did not pass")', "pass"),
        ("verify", 'raise AssertionError("the stress run did not reach the bound")', "pass"),
    ],
    "test_verifier_rejects_changed_numbers_hashes_groups_pairs_and_selection":
        ("verify", "elif not same(got, want):", "elif False:"),
    "test_verifier_checks_average_linkage_properties_directly":
        ("verify", "inside += mean > distance_cut + tolerance", "inside += mean > distance_cut + 10"),
    "test_verifier_hashes_match_the_trial_definitions":
        ("verify", "copy.sort_indices()", "pass"),
    "test_verifier_reimplements_todays_rule_including_exact_twins":
        ("verify", 'for name in ("normalized_url", "content_hash"):', 'for name in ("normalized_url",):'),
    "test_verifier_metrics_match_the_trial_on_random_groupings":
        ("verify", "if sizes[group] >= 3 and len(publishers) >= 3)", "if sizes[group] >= 3 and len(publishers) >= 2)"),
    "test_verifier_dbscan_reference_matches_the_trial_function":
        ("verify", "core = [len(near[i]) >= MIN_SAMPLES for i in range(n)]", "core = [len(near[i]) >= MIN_SAMPLES + 1 for i in range(n)]"),
    "test_verifier_refuses_other_folders_and_an_existing_env_file":
        ("verify", "if not root.is_relative_to(allowed) or root == allowed:", "if False:"),
    "test_verifier_splits_the_pairs_a_rule_did_not_keep_from_today_by_reason": [
        ("verify", 'guard = ~excluded & ~outside & (stories["publisher"][left] == stories["publisher"][right]) & (gap > GUARD_US)',
         'guard = ~excluded & ~outside & (stories["publisher"][left] == stories["publisher"][right]) & (gap >= GUARD_US)'),
        ("verify", "outside = ~excluded & (gap > WINDOW_US)", "outside = ~excluded & (gap >= WINDOW_US)"),
        ("verify", 'excluded = ~(stories["eligible"][left] & stories["eligible"][right])',
         'excluded = np.zeros(len(left), dtype=bool)'),
        ("verify", "guard = ~excluded & ~outside &", "guard = ~excluded &"),
    ],
    "test_frozen_loader_returns_what_the_trial_froze_at_any_commit_and_names_the_stories":
        ("frozen", '"separated": apart,', '"separated": candidates,'),
    "test_frozen_loader_applies_the_same_selection_rule_as_the_trial": [
        ("frozen", 'arm["largest_group"] <= MAX_GROUP:', 'arm["largest_group"] < MAX_GROUP:'),
        ("frozen", 'if arm and arm["status"] == "ok" and arm["identical_runs"] and', 'if arm and arm["status"] == "ok" and'),
        ("frozen", 'ORDER = ("linkage-0.5", "dbscan-0.5",', 'ORDER = ("dbscan-0.5", "linkage-0.5",'),
    ],
    "test_frozen_loader_refuses_a_changed_file_extra_files_and_changed_assignments_or_populations": [
        ("frozen", "if sha(frozen / name) != expected:", "if False:"),
        ("frozen", 'if {path.name for path in frozen.iterdir()} - {"frozen.json"} != set(manifest["files"]):', "if False:"),
        ("frozen", 'if hashlib.sha256(json.dumps(groups).encode()).hexdigest() != manifest["groups_sha256"]:', "if False:"),
        ("frozen", 'raise ValueError("the frozen populations are not consistent with the frozen assignments")', "pass"),
    ],
    "test_frozen_loader_binds_the_manifest_to_the_saved_result_and_selection": [
        ("frozen", 'raise ValueError("the saved result or selection differs from the one that was frozen")', "pass"),
        ("frozen", 'raise ValueError("frozen.json does not match the saved selection")', "pass"),
        ("frozen", 'raise ValueError("the saved selection does not follow the fixed rule")', "pass"),
        ("frozen", 'raise ValueError("the frozen assignments differ from the selected rule\'s saved groups")', "pass"),
        ("frozen", 'raise ValueError("the frozen candidate pairs differ from the saved result")', "pass"),
        ("frozen", 'raise ValueError("the frozen inputs differ from the saved result\'s inputs")', "pass"),
        ("frozen", 'if not manifest["inputs"] == result["inputs"] == read(folder / "inputs/inputs.json"):',
         'if not manifest["inputs"] == result["inputs"]:'),
        ("frozen", 'if not manifest["inputs"] == result["inputs"] == read(folder / "inputs/inputs.json"):',
         'if not result["inputs"] == read(folder / "inputs/inputs.json"):'),
    ],
    "test_frozen_loader_refuses_another_snapshot_and_groups_not_named_by_their_first_member": [
        ("frozen", 'raise ValueError("the snapshot differs from the one that was frozen")', "pass"),
        ("frozen", 'raise ValueError("the frozen group IDs do not name each group by its first member in the snapshot")', "pass"),
        ("frozen", 'raise ValueError("the frozen inputs differ from the saved result\'s inputs")', "pass"),
    ],
    "test_frozen_loader_command_prints_counts_only_and_refuses_other_folders_and_an_env_file": [
        ("frozen", 'if os.environ.get("NEWS_ENV_FILE") != "/nonexistent/x.env":', "if False:"),
        ("frozen", "if not args.folder.resolve().is_relative_to(ALLOWED.resolve()) or args.folder.resolve() == ALLOWED.resolve():", "if False:"),
        ("frozen", '"story_ids_checked": "ids" in loaded', '"story_ids_checked": True'),
        ("frozen", 'together["sim"].astype(np.float64) < 0.5', 'together["sim"].astype(np.float64) < 0.4'),
    ],
}
FILES = {"events": "poc/poc5_events.py", "verify": "poc/poc5_verify.py", "frozen": "poc/poc5_frozen.py"}


def mutations(only: str | None = None) -> dict:
    test_path = ML / "tests/newsmlv2/test_poc_events.py"
    tests = {node.name for node in ast.walk(ast.parse(test_path.read_text())) if isinstance(node, ast.FunctionDef)
             and node.name.startswith("test_")}
    if tests != MUTATIONS.keys():
        raise RuntimeError(f"every new test needs at least one targeted mutation: {sorted(tests ^ MUTATIONS.keys())}")
    if clashes := sorted(name for name in tests for other in tests if name != other and name in other):
        raise RuntimeError(f"pytest -k would also select longer test names: {clashes}")
    sources = {key: (ML / relative).read_text() for key, relative in FILES.items()}
    records = []
    with tempfile.TemporaryDirectory(prefix="newsbot-poc5-mutations-", dir="/tmp") as name:
        root = Path(name) / "ml"
        for relative in ("poc", "tests/newsmlv2", "src/newsrec", "src/newsmlv2"):
            (root / relative).mkdir(parents=True)
        for relative in ("poc/harness.py", "poc/poc3_clusters.py", "poc/poc5_events.py", "poc/poc5_verify.py",
                         "poc/poc5_frozen.py", "uv.lock", "tests/newsmlv2/test_poc_events.py",
                         "tests/newsmlv2/conftest.py", "src/newsrec/model.py", "src/newsmlv2/dedup.py",
                         "src/newsrec/data.py"):
            shutil.copyfile(ML / relative, root / relative)
        environment = {**os.environ, "NEWS_ENV_FILE": "/nonexistent/x.env",
                       "PYTHONPATH": str(ML / "src"), "PYTHONDONTWRITEBYTECODE": "1"}
        command = [sys.executable, "-m", "pytest", "-c", str(ML / "pyproject.toml"),
                   str(root / "tests/newsmlv2/test_poc_events.py"), "--tb=no", "-q", "-p", "no:cacheprovider",
                   f"--junitxml={root / 'mutation-result.xml'}"]
        for test, value in MUTATIONS.items():
            if only and only not in test:
                continue
            for variant, (key, old, new) in enumerate(value if isinstance(value, list) else [value], 1):
                if old not in sources[key]:
                    raise RuntimeError(f"mutation anchor missing: {test} variant {variant}")
                target = root / FILES[key]
                target.write_text(sources[key].replace(old, new, 1))
                completed = subprocess.run([*command, "-k", test], cwd=ML, env=environment, capture_output=True, text=True)
                target.write_text(sources[key])
                result_path = root / "mutation-result.xml"
                suites = list(ET.parse(result_path).getroot().iter("testsuite")) if result_path.exists() else []
                failures = sum(int(suite.get("failures", "0")) for suite in suites)
                errors = sum(int(suite.get("errors", "0")) for suite in suites)
                selected = sum(int(suite.get("tests", "0")) for suite in suites)
                result_path.unlink(missing_ok=True)
                if completed.returncode != 1 or (failures, errors, selected) != (1, 0, 1):
                    raise RuntimeError(f"mutation was not caught by {test} variant {variant}:\n"
                                       f"{completed.stdout[-1500:]}\n{completed.stderr[-1500:]}")
                records.append({"test": test, "variant": variant, "file": FILES[key], "mutation_caught": True})
    return {"tests": len(tests), "tests_mutated": len({record["test"] for record in records}), "mutations": len(records),
            "caught": sum(record["mutation_caught"] for record in records), "only": only, "records": records,
            "temporary_files_removed": not Path(name).exists()}


def main() -> None:
    import poc5_events as trial
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command", choices=("rehearse", "mutations", "stress"))
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--articles", type=int, default=50_000)
    parser.add_argument("--only", help="mutations: only the tests whose name has this text (a quick check, not evidence)")
    args = parser.parse_args()
    trial.require_no_env_file()
    output = trial.output_directory(args.output)
    with trial.offline(), threadpool_limits(limits=trial.THREADS):
        result = {"rehearse": lambda: rehearse(args.articles), "mutations": lambda: mutations(args.only),
                  "stress": stress}[args.command]()
    output.parent.mkdir(parents=True, exist_ok=True)
    trial.save(output, {**result, "startup": trial.STARTUP})
    print(json.dumps({key: value for key, value in result.items() if key not in ("records", "rules", "verifier_linkage")}))


if __name__ == "__main__":
    main()
