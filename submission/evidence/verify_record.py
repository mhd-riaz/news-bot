"""Check Phase 1 records without rerunning training, judging articles or reading settings."""

from __future__ import annotations

import ast
import hashlib
import json
import re
import subprocess
import zipfile
from datetime import UTC, datetime
from pathlib import Path
from xml.etree import ElementTree as ET

ROOT = Path(__file__).resolve().parents[2]
HERE = Path(__file__).resolve().parent


def load(name: str) -> dict:
    return json.loads((HERE / name).read_text(encoding="utf-8"))


def sha(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def main() -> None:
    metrics = load("metrics.json")
    demo = load("logs/local-demo.json")
    browser = load("logs/browser-session.json")
    evidence_path = HERE / "evidence.md"
    evidence = evidence_path.read_text(encoding="utf-8")
    checks: dict[str, bool] = {}
    source_hashes = {}
    for name, entry in metrics.items():
        if isinstance(entry, dict) and "source_sha256" in entry:
            path = ROOT / entry["source"]
            actual = sha(path)
            source_hashes[entry["source"]] = actual
            checks["saved_source_hash:" + name] = actual == entry["source_sha256"]
    commit = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=ROOT, text=True).strip()
    checks["reviewed_commit"] = commit == metrics["reviewed_commit"] == demo["reviewed_commit"]
    live = metrics["live_demo"]
    checks["live_probe_passed"] = demo["pass"] and all(case["pass"] for case in demo["cases"])
    checks["live_timestamp"] = live["observed_at"] == demo["at"]
    checks["live_counts"] = (
        live["articles"] == demo["metadata"]["articles"]
        and live["fresh_articles"] == demo["metadata"]["windows"]["fresh"]
        and live["archive_articles"] == demo["metadata"]["windows"]["archive"]
        and live["yesterday_articles"] == demo["metadata"]["windows"]["yesterday"]
        and live["scenarios_passed"] == len(demo["cases"]) == live["scenario_count"]
        and live["health_routes_passed"] == sum(x["http_status"] == 200 for x in demo["health"].values())
    )
    by_name = {case["name"]: case for case in demo["cases"]}
    checks["live_result_counts"] = all(
        len(by_name[name]["items"]) == count for name, count in live["returned_counts"].items()
    )
    checks["observed_missing_classifications"] = all(
        sum(not item.get("classification_status") for item in by_name[name]["items"]) == count
        for name, count in live["classification_status_missing_in_returned_rows"].items()
    )
    checks["actual_date_boundaries_checked"] = all(
        case["checks"].get("publication_age_zero_to_30_days") is True
        if case["input"]["window"] == "fresh"
        else case["checks"].get("publication_day_matches_edition") is True
        for case in demo["cases"]
    )
    checks["browser_initially_empty"] = browser["new_reader"]["afterline_local_storage"] == {}
    checks["browser_returning_profile_survived_reload"] = browser["returning_after_reload"]["pass"]
    ui = browser["personalized_ui_request"]
    matching = by_name["returning_reader_tfidf"]
    checks["actual_ui_request_matches_probe"] = (
        ui["input"] == matching["input"]
        and ui["returned_ids"] == [item["id"] for item in matching["items"]]
        and ui["snapshot_id"] == matching["snapshot_id"]
    )
    checks["current_quality_not_invented"] = all(
        value is None
        for method in metrics["current_recommender_quality"]["methods"].values()
        for value in method.values()
    )
    checks["historical_originals_absent"] = not (ROOT / metrics["historical_documentation_only"]["missing_artifact_directory"]).exists()
    checks["history_excluded_from_verified_charts"] = metrics["historical_documentation_only"]["chart_eligible_as_verified_comparison"] is False
    sim = metrics["ai_simulated_evaluation"]
    sim_dir = HERE / "simulated"
    sim_results = json.loads((sim_dir / "results.json").read_text())
    for name, digest in sim["inputs_sha256"].items():
        checks["simulated_input_hash:" + name] = sha(ROOT / name) == digest
    checks["simulated_numbers_match_results"] = (
        sim["summary"] == sim_results["summary"]
        and sim["paired_ndcg_differences"] == sim_results["paired_ndcg_differences"]
        and sim["association_rules"]["kept_rules"] == sim_results["association_rules"]["kept_rules"]
    )
    grades = [json.loads(line) for line in (sim_dir / "grades.jsonl").read_text().splitlines()]
    rankings = json.loads((sim_dir / "rankings.json").read_text())
    checks["simulated_grades_cover_blind_pools"] = sorted((g["persona"], g["article_id"]) for g in grades) == sorted(
        (reader["id"], article) for reader in rankings["readers"] for article in reader["blind_pool"]
    ) and len(grades) == sim["graded_pairs"]
    checks["simulated_label_everywhere"] = (
        sim["label"] == "AI-simulated"
        and sim_results["label"] == "ai-simulated"
        and all(g["label_source"] == "ai-simulated" for g in grades)
        and sim["merge_with_real_or_human_metrics"] is False
    )
    owner = metrics["human_owner_evaluation"]
    owner_dir = HERE / "human"
    owner_results = json.loads((owner_dir / "results.json").read_text())
    for name, digest in owner["inputs_sha256"].items():
        checks["owner_input_hash:" + name] = sha(ROOT / name) == digest
    checks["owner_numbers_match_results"] = (
        owner["summary"] == owner_results["summary"]
        and owner["per_profile"] == owner_results["per_profile"]
        and owner["paired_ndcg_differences"] == owner_results["paired_ndcg_differences"]
        and owner["association_rules"]["kept_rules"] == owner_results["association_rules"]["kept_rules"]
    )
    owner_grades = [json.loads(line) for line in (owner_dir / "grades.jsonl").read_text().splitlines()]
    owner_rankings = json.loads((owner_dir / "rankings.json").read_text())
    checks["owner_grades_cover_blind_pools"] = sorted((g["interest"], g["article_id"]) for g in owner_grades) == sorted(
        (profile["interest"], article) for profile in owner_rankings["profiles"] for article in profile["blind_pool"]
    ) and len(owner_grades) == owner["graded_pairs"]
    checks["owner_label_kept_separate"] = (
        owner_results["label"] == "human-owner"
        and all(g["label_source"] == "human-owner" and g["grade"] in (0, 1, 2) for g in owner_grades)
        and owner["merge_with_ai_simulated_metrics"] is False
        and not set(owner["inputs_sha256"]) & set(sim["inputs_sha256"])
    )
    tests = metrics["newly_run_tests"]
    checks["ml_test_execution_and_count"] = (
        "44/59 tests collected" in (HERE / "logs/ml-test-collection.log").read_text()
        and (HERE / "logs/ml-tests.log").read_text().split()[0] == "." * tests["ml_ranker"]["passed"]
        and "[100%]" in (HERE / "logs/ml-tests.log").read_text()
    )
    checks["server_test_log"] = f'{tests["server_reader_and_ranker"]["passed"]} passed' in (HERE / "logs/server-tests.log").read_text()
    checks["frontend_test_log"] = f'{tests["frontend_reader_and_profile"]["passed"]} passed' in (HERE / "logs/frontend-tests.log").read_text()
    collector_log = (HERE / "logs/collector-tests.log").read_text()
    checks["collector_test_log"] = len(re.findall(r"^ok\s", collector_log, re.MULTILINE)) == tests["collector_classification"]["packages_passed"]
    for path in (ROOT / "submission/STATUS.md", evidence_path):
        for target in re.findall(r"\[[^\]]+\]\(([^)]+)\)", path.read_text()):
            if "://" not in target:
                checks["link:" + target] = (path.parent / target.split("#", 1)[0]).exists()
    defined_ids = set(re.findall(r"^#{2,3} (EV-[A-Z]+-\d+)", evidence, re.MULTILINE))
    for key, entry in metrics.items():
        if isinstance(entry, dict):
            ids = entry.get("evidence_ids", []) + ([entry["evidence_id"]] if "evidence_id" in entry else [])
            checks["metric_evidence:" + key] = set(ids).issubset(defined_ids)
    for name in ("verify_local.py", "verify_record.py", "simulated/simulate_eval.py", "human/owner_eval.py"):
        ast.parse((HERE / name).read_text())
    checks["content_draft_exists"] = (ROOT / "submission/submission-content.md").is_file()
    build_script = ROOT / "submission/build/build_submission.py"
    pdf_path = ROOT / "submission/final/project-report.pdf"
    pptx_path = ROOT / "submission/final/project-presentation.pptx"
    asset_dir = ROOT / "submission/final/assets"
    checks["submission_build_script_exists"] = build_script.is_file()
    checks["final_pdf_exists"] = pdf_path.is_file() and pdf_path.read_bytes().startswith(b"%PDF-")
    checks["final_visual_assets_exist"] = asset_dir.is_dir() and any(asset_dir.glob("*.png"))
    if pptx_path.is_file():
        slide_count = len(re.findall(
            r"^### Slide \d{2} — ", (ROOT / "submission/submission-content.md").read_text(),
            re.MULTILINE,
        ))
        with zipfile.ZipFile(pptx_path) as package:
            names = set(package.namelist())
            checks["final_pptx_package_valid"] = package.testzip() is None
            checks["final_pptx_slide_and_note_count"] = (
                sum(bool(re.fullmatch(r"ppt/slides/slide\d+\.xml", name)) for name in names) == slide_count
                and sum(bool(re.fullmatch(r"ppt/notesSlides/notesSlide\d+\.xml", name)) for name in names) == slide_count
            )
            if slide_count == 13 and "ppt/slides/slide13.xml" in names:
                ns = {
                    "p": "http://schemas.openxmlformats.org/presentationml/2006/main",
                    "a": "http://schemas.openxmlformats.org/drawingml/2006/main",
                }
                score_slide = ET.fromstring(package.read("ppt/slides/slide13.xml"))
                cells = {}
                for shape in score_slide.findall(".//p:sp", ns):
                    metadata = shape.find("p:nvSpPr/p:cNvPr", ns)
                    if metadata is not None:
                        cells[metadata.attrib["name"]] = "".join(
                            node.text or "" for node in shape.findall(".//a:t", ns)
                        )
                for label, study in (("Owner scores", "human_owner_evaluation"),
                                     ("Simulated scores", "ai_simulated_evaluation")):
                    checks["score_slide_matches:" + study] = all(
                        cells.get(f"{label} r{row} c{column}") == f'{metrics[study]["summary"][method][measure]:.4f}'
                        for row, method in enumerate(("tfidf", "svd", "neural", "cold_start"), 2)
                        for column, measure in ((2, "precision_at_5"), (3, "pooled_ndcg_at_5"))
                    )
                grouping = metrics["offline_poc3_clustering"]
                for row, method in enumerate(("minibatch", "kmeans"), 2):
                    matches = []
                    for column, measure in ((2, "silhouette_mean"), (3, "seed_ari_mean")):
                        values = [snapshot[method][measure] for snapshot in grouping["snapshots"]]
                        matches.append(cells.get(f"Grouping scores r{row} c{column}") ==
                                       f"{min(values):.4f}–{max(values):.4f}")
                    checks["score_slide_matches:" + method] = all(matches)
                rebuild = grouping["rebuild"]
                checks["score_slide_rebuild_target_not_lowered"] = (
                    cells.get("Rebuild score") ==
                    f'{rebuild["kmeans_ari_mean"]:.4f} < {rebuild["required_minimum_ari"]:.2f}'
                    and rebuild["kmeans_ari_mean"] < rebuild["required_minimum_ari"]
                    and cells.get("Rebuild status") == "Minimum target NOT MET"
                )
    else:
        checks["final_pptx_package_valid"] = False
        checks["final_pptx_slide_and_note_count"] = False
    captures = browser["saved_captures"]
    capture_files = {entry["file"]: entry["sha256"] for entry in captures.values() if isinstance(entry, dict) and "file" in entry}
    for name, digest in capture_files.items():
        checks["saved_capture_hash:" + name] = (ROOT / name).exists() and sha(ROOT / name) == digest
    screenshot_files = {f"submission/evidence/screenshots/{path.name}" for path in (HERE / "screenshots").iterdir()}
    checks["every_screenshot_recorded"] = screenshot_files <= set(capture_files)
    ui_response = json.loads((ROOT / captures["for_you_ui_response"]["file"]).read_text())
    checks["saved_ui_response_matches_ui_request"] = (
        [item["id"] for item in ui_response["items"]] == ui["returned_ids"]
        and ui_response["snapshot_id"] == ui["snapshot_id"]
        and captures["for_you_ui_response"]["same_ids_as_personalized_ui_request"] is True
    )
    diff = subprocess.run(
        ["git", "diff", "--check", "--", "docs/project/roadmap.md", "submission"],
        cwd=ROOT, text=True, capture_output=True, check=False,
    )
    checks["git_diff_check"] = diff.returncode == 0
    worktree = subprocess.check_output(["git", "status", "--short"], cwd=ROOT, text=True).splitlines()
    checks["only_task_files_changed"] = all(
        line[3:] == "docs/project/roadmap.md" or line[3:].startswith("submission/") for line in worktree
    )
    result = {
        "at": datetime.now(UTC).isoformat(),
        "command": "ml/.venv/bin/python -B submission/evidence/verify_record.py",
        "reviewed_commit": commit,
        "checks": checks,
        "pass": all(checks.values()),
        "saved_source_hashes": source_hashes,
        "metrics_sha256": sha(HERE / "metrics.json"),
        "evidence_sha256": sha(evidence_path),
        "material_working_tree_changes": worktree,
        "diff_check_output": diff.stdout + diff.stderr,
    }
    (HERE / "logs/record-verification.json").write_text(json.dumps(result, indent=2) + "\n")
    print(json.dumps({"pass": result["pass"], "checks": len(checks), "failed": [name for name, passed in checks.items() if not passed]}, indent=2))
    if not result["pass"]:
        raise SystemExit(1)


if __name__ == "__main__":
    main()
