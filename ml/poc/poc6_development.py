"""Made-up full-size rehearsal and targeted test mutations for POC.6. Never reads the real dataset.

From ml/, with NEWS_ENV_FILE=/nonexistent/x.env:
  artifacts/poc/poc-6/env/venv/bin/python poc/poc6_development.py rehearse --output artifacts/poc/poc-6/<commit>/rehearsal.json
  uv run --no-sync python poc/poc6_development.py mutations --output artifacts/poc/poc-6/<commit>/mutations.json
The rehearsal needs the POC.6 environment (spaCy's model and mlxtend); the mutations use the locked one, as CI
does. The made-up snapshot, its outputs and the mutant copies live in /tmp and are deleted on exit.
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

ML = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(Path(__file__).resolve().parent))

SYLLABLES = ("ka", "lo", "mi", "ra", "ten", "vo", "zu", "bel", "dor", "fin", "gar", "hul", "jas", "kel", "mor",
             "nim", "pal", "quin", "ros", "sut", "tar", "ul", "vin", "wex", "yor", "zan")
TOPICS = ("politics", "technology", "sport", "business_economy", "health", "science_space")


def made_up_word(rng: np.random.Generator, parts: int = 2) -> str:
    return "".join(rng.choice(SYLLABLES) for _ in range(parts)).capitalize()


def synthetic_snapshot(root: Path, articles: int = 50_000) -> tuple[Path, Path]:
    """Made-up stories about made-up people, companies and places, in storylines over 23 Nov to 7 Dec 2026."""
    from scipy import sparse
    from sklearn.feature_extraction.text import TfidfVectorizer

    rng = np.random.default_rng(20261207)
    snapshot = root / "snapshot"
    snapshot.mkdir(parents=True)
    people = sorted({f"{made_up_word(rng)} {made_up_word(rng, 3)}" for _ in range(900)})
    companies = sorted({f"{made_up_word(rng)} {rng.choice(['Holdings', 'Bank', 'Motors', 'Labs'])}" for _ in range(400)})
    places = sorted({made_up_word(rng, 3) for _ in range(150)})
    publishers = sorted({f"{made_up_word(rng)} Times" for _ in range(20)})
    storylines = [{"person": rng.choice(people), "company": rng.choice(companies), "place": rng.choice(places),
                   "words": [made_up_word(rng).lower() for _ in range(3)]} for _ in range(3000)]
    weights = 1 / np.arange(1, len(storylines) + 1) ** 0.8
    weights /= weights.sum()
    templates = ("{person} met leaders of {company} in {place} on Tuesday to discuss the {w0} {w1}.",
                 "{company} said {person} will visit {place} next week about the {w2} plan.",
                 "Officials in {place} praised {person} after the {company} announcement on {w0}.",
                 "{person}, the chief of {company}, spoke in {place} about {w1} and {w2}.")
    start = datetime(2026, 11, 23, tzinfo=UTC)
    rows, groups, topics = [], [], []
    for k in range(articles):
        story_id = f"rehearsal-{k:06d}"
        if rows and rng.random() < 0.05:  # a copy of the previous story joins its group
            copy = dict(rows[-1], id=story_id)
            rows.append(copy)
            groups.append(groups[-1])
            topics.append({"id": story_id, "topic": topics[-1]["topic"], "score": 0.9})
            continue
        line = storylines[int(rng.choice(len(storylines), p=weights))]
        other = {"person": rng.choice(people), "company": rng.choice(companies), "place": rng.choice(places)}
        fill = {**line, "w0": line["words"][0], "w1": line["words"][1], "w2": line["words"][2]}
        sentences = [rng.choice(templates).format(**fill) for _ in range(int(rng.integers(2, 5)))]
        sentences.append(rng.choice(templates).format(**{**fill, **other}))
        publisher = str(rng.choice(publishers))
        if rng.random() < 0.1:
            sentences.append(f"The report was first carried by {publisher}.")
        moment = start + timedelta(seconds=int(rng.integers(15 * 86_400)))
        published = moment.isoformat() if rng.random() > 0.005 else moment.replace(tzinfo=None).isoformat()
        text = " ".join(sentences)
        rows.append({"id": story_id, "title": f"{line['person']} and {line['company']} in {line['place']}",
                     "text": text, "display_text": text[:120], "publisher": publisher, "source_name": publisher,
                     "published_at": published, "date_verified": bool(rng.random() > 0.005),
                     "collected_at": (moment + timedelta(minutes=20)).isoformat()})
        groups.append(story_id)
        draw = rng.random()
        topic = "politics" if draw < 0.3 else "unsorted" if draw < 0.31 else str(rng.choice(TOPICS[1:]))
        topics.append({"id": story_id, "topic": topic, "score": 0.9})
    (snapshot / "documents.jsonl").write_text("".join(json.dumps(row) + "\n" for row in rows), encoding="utf-8")
    (snapshot / "groups.json").write_text(json.dumps(groups), encoding="utf-8")
    matrix = TfidfVectorizer(stop_words="english", sublinear_tf=True, min_df=2, dtype=np.float32).fit_transform(
        [f"{row['title']} {row['text']}" for row in rows])
    sparse.save_npz(snapshot / "tfidf.npz", matrix.tocsr())
    topics_path = root / "topics.json"
    topics_path.write_text(json.dumps(topics), encoding="utf-8")
    return snapshot, topics_path


CHILD = (
    "import sys; from pathlib import Path; import poc6_rules as p\n"
    "p.OUTPUT_ROOT = Path(sys.argv[1]); p.ensure_clean = lambda: None\n"
    "from threadpoolctl import threadpool_limits\n"
    "inputs = p.Inputs(Path(sys.argv[2]), Path(sys.argv[3]), None)\n"
    "with p.offline(), threadpool_limits(limits=p.THREADS):\n"
    "    p.run_step(inputs, Path(sys.argv[4]), sys.argv[5], int(sys.argv[6]))\n"
)


def tamper_checks(trial: Path, sheets: Path, snapshot: Path, topics: Path, root: Path) -> dict:
    """The independent check must say no when one saved rule, one link or one sheet cell is changed."""
    import poc6_verify as v

    def edit_rule(folder: Path) -> None:
        mined = json.loads((folder / "full-1.rules.json").read_text())
        mined["rules"][0]["both"] += 1
        (folder / "full-1.rules.json").write_text(json.dumps(mined))

    def drop_link(folder: Path) -> None:
        links = json.loads((folder / "followups-1.links.json").read_text())
        links["links"] = links["links"][1:]
        (folder / "followups-1.links.json").write_text(json.dumps(links))

    def edit_sheet(folder: Path) -> None:
        sheet = folder.parent / "sheets" / "rule-sheet.csv"
        sheet.write_text(sheet.read_text().replace("Stories", "Articles", 1))

    caught = {}
    for name, change in (("rule", edit_rule), ("link", drop_link), ("sheet", edit_sheet)):
        copy = root / f"tamper-{name}"
        shutil.copytree(trial, copy / "trial")
        shutil.copytree(sheets, copy / "sheets")
        change(copy / "trial")
        report = v.recalculate(copy / "trial", copy / "sheets", snapshot=snapshot, topics_path=topics, pinned=None)
        caught[name] = not report["verified"]
        shutil.rmtree(copy)
    return caught


def rehearse(articles: int = 50_000) -> dict:
    import poc6_rules as p
    import poc6_verify as v

    started, load_before = time.perf_counter(), list(os.getloadavg())
    with tempfile.TemporaryDirectory(prefix="newsbot-poc6-rehearsal-", dir="/tmp") as name:
        root = Path(name)
        snapshot, topics = synthetic_snapshot(root / "inputs", articles)
        outputs = root / "outputs"
        commit = p.STARTUP["commit"][:7]
        trial_dir, sheets_dir = outputs / commit / "trial", outputs / commit / "sheets"
        inputs = p.Inputs(snapshot, topics, None)

        def spawn(_inputs: object, folder: Path, step: str, repeat: int) -> None:
            completed = subprocess.run(
                [sys.executable, "-c", CHILD, str(outputs), str(snapshot), str(topics), str(folder), step, str(repeat)],
                cwd=ML / "poc", env={**os.environ, "NEWS_ENV_FILE": "/nonexistent/x.env"}, capture_output=True,
                text=True)
            if completed.returncode:
                raise RuntimeError(f"made-up {step} failed:\n{completed.stderr[-4000:]}")

        with patch.object(p, "OUTPUT_ROOT", outputs), patch.object(p, "ensure_clean", lambda: None):
            result = p.trial(inputs, trial_dir, spawn=spawn)
            manifest = p.make_sheets(trial_dir, sheets_dir, inputs)
        checked = time.perf_counter()
        report = v.recalculate(trial_dir, sheets_dir, snapshot=snapshot, topics_path=topics, pinned=None)
        verifier_seconds = time.perf_counter() - checked
        caught = tamper_checks(trial_dir, sheets_dir, snapshot, topics, root)
        summary = {"synthetic": True, "articles": articles, "load_average_before": load_before,
                   "bars": result["bars"], "ner_seconds": result["ner"]["ner_seconds"],
                   "seconds": result["seconds"], "peak_memory_bytes": result["peak_memory_bytes"],
                   "article_rules": result["article_rules"],
                   "followups": {key: value for key, value in result["followups"].items() if key.endswith(
                       ("frequent", "rules", "links", "seeds", "linked_seeds", "above_max", "groups_with_day"))},
                   "sheets": {key: manifest[key] for key in ("rules", "links", "shown_stories")},
                   "verified": report["verified"], "verifier_checks": report["checks"],
                   "verifier_seconds": verifier_seconds, "tampering_caught": caught}
    summary["temporary_files_removed"] = not root.exists()
    summary["elapsed_seconds"] = time.perf_counter() - started
    if not (summary["verified"] and all(caught.values()) and summary["temporary_files_removed"]):
        raise AssertionError(f"the rehearsal did not pass: {json.dumps(summary, default=str)[:3000]}")
    return summary


# --- mutations: every new test must fail when the behaviour it guards is broken -------------------------------

R = "rules"
MUTATIONS: dict[str, list[tuple[str, str, str]]] = {
    "test_clean_name_follows_the_fixed_order": [
        (R, '    name = name.replace(".", "")', "    name = name"),
        (R, '    name = re.sub(r"^the\\s+", "", name)', "    name = name"),
        (R, "return name if len(name) >= 2 and", "return name if len(name) >= 1 and"),
    ],
    "test_story_names_map_a_surname_only_to_one_longer_person": [
        (R, "            if len(matches) == 1:", "            if len(matches) >= 1:"),
        (R, "        if name not in own:\n            names.add(name)", "        if True:\n            names.add(name)"),
        (R, '        if label == "PERSON" and " " not in name:', '        if " " not in name:'),
    ],
    "test_article_baskets_use_own_publisher_and_skip_unsorted_topics": [
        (R, '        if topics[row["id"]] != UNSORTED:', "        if True:"),
    ],
    "test_support_cutoffs_are_exact_integers": [
        (R, "    return count * MAX_SUPPORT.denominator > baskets", "    return count * MAX_SUPPORT.denominator >= baskets"),
        (R, "    return count * MIN_SUPPORT.denominator >= baskets", "    return count * MIN_SUPPORT.denominator > baskets"),
        (R, "    keep = ((counts * MAX_SUPPORT.denominator <= baskets", "    keep = ((counts * MAX_SUPPORT.denominator < baskets"),
    ],
    "test_mine_rules_matches_brute_force_pair_counts": [
        (R, '            rules.append({"left": b, "right": a, "both": both, "left_count": kept[b], "right_count": kept[a]})',
         "            pass"),
    ],
    "test_mine_rules_drop_items_above_twenty_percent_and_need_lift_above_one": [
        (R, "        if both * n > kept[a] * kept[b]:", "        if both * n >= kept[a] * kept[b]:"),
        (R, "if not over_max(count, n) and at_floor(count, n)}", "if at_floor(count, n)}"),
    ],
    "test_mine_rules_refuses_an_inconsistent_miner": [
        (R, "    if singles != kept or not all(", "    if False or not all("),
        (R, "        count = exact_count(support, len(baskets))", "        count = round(float(support) * len(baskets))"),
    ],
    "test_top_rules_keep_one_direction_and_rank_by_support_times_lift": [
        (R, '(rule["left_count"], rule["left"]) < (other["left_count"], other["left"])',
         '(rule["left_count"], rule["left"]) > (other["left_count"], other["left"])'),
        (R, 'key=lambda rule: (-score(rule), -rule["both"],', 'key=lambda rule: (-score(rule), rule["both"],'),
    ],
    "test_subset_positions_are_fixed_sorted_and_distinct": [
        (R, "    return sorted(int(k) for k in np.random.default_rng(SEED)",
         "    return list(int(k) for k in np.random.default_rng(SEED)"),
    ],
    "test_verified_time_needs_a_verified_time_zone_aware_date": [
        (R, '    if row.get("date_verified") is not True or not isinstance(value, str):',
         "    if not isinstance(value, str):"),
        (R, "    return moment if moment.utcoffset() is not None else None", "    return moment"),
    ],
    "test_group_table_uses_the_earliest_verified_time_and_its_india_date": [
        (R, "        if group not in best or key < best[group][0]:", "        if group not in best or key > best[group][0]:"),
        (R, "key[0].astimezone(INDIA).date())", "key[0].date())"),
    ],
    "test_followups_match_a_brute_force_version_of_the_rules": [
        (R, "        later = [group for k in range(1, WINDOW_DAYS + 1)", "        later = [group for k in range(0, WINDOW_DAYS + 1)"),
        (R, "        alike = values >= COSINE_CUT", "        alike = values >= COSINE_CUT + 0.2"),
        (R, "        t1_blocks.append(binary(shares @ later_rows))",
         "        t1_blocks.append(binary(sparse.csr_matrix(np.ones((len(seeds), len(later)), dtype=np.int32)) @ later_rows))"),
    ],
    "test_followup_rules_need_lift_above_one": [
        (R, "            & (both * seeds_total > t0_counts[left] * t1_counts[right]))",
         "            & (both * seeds_total >= 0))"),
        (R, "            & (both * seeds_total > t0_counts[left] * t1_counts[right]))",
         "            & (both * seeds_total >= t0_counts[left] * t1_counts[right]))"),
    ],
    "test_followup_links_need_the_window_the_cosine_cut_and_a_rule": [
        (R, "        later = [group for k in range(1, WINDOW_DAYS + 1)", "        later = [group for k in range(1, WINDOW_DAYS + 2)"),
        (R, "            if matched is None or matched.nnz == 0:", "            if matched is None:"),
        (R, "        alike = values >= COSINE_CUT", "        alike = values >= COSINE_CUT - 0.01"),
    ],
    "test_sample_links_draws_30_seeds_with_their_best_link": [
        (R, 'key=lambda link: (-link["cosine"], link["later_us"], link["later"]))',
         'key=lambda link: (-link["cosine"], -link["later_us"], link["later"]))'),
        (R, "    if len(linked) >= LINK_SAMPLE:", "    if len(linked) > LINK_SAMPLE:"),
    ],
    "test_rule_words_and_formula_safe_cells": [
        (R, "    if value.lstrip().startswith(FORMULA_STARTS)", "    if value.startswith(FORMULA_STARTS)"),
        (R, '"also tend to be about {right}"', '"also tend to mention {right}"'),
    ],
    "test_spellings_pick_the_most_common_then_alphabetical": [
        (R, "key=lambda pair: (-pair[1], pair[0]))[0]", "key=lambda pair: (pair[1], pair[0]))[0]"),
        (R, '                counts[name][" ".join(text.split())] += 1', "                counts[name][text] += 1"),
    ],
    "test_make_sheets_hides_numbers_escapes_formulas_and_lists_shown_stories": [
        (R, '**{f"{field}_first": sheet_cell(first[field]) for field in STORY_FIELDS},',
         '**{f"{field}_first": first[field] for field in STORY_FIELDS},'),
        (R, '        shown_groups.update((link["seed"], link["later"]))', "        pass"),
        (R, "        stream.write(contents)\n    path.chmod(0o600)", "        stream.write(contents)"),
        (R, '    if json_sha256(selection) != result["selection_sha256"] or inputs.hashes()',
         "    if False and inputs.hashes()"),
    ],
    "test_guards_refuse_wrong_places_files_and_settings": [
        (R, "            or path.relative_to(root).parts[0] != commit[:7]):", "            ):"),
        (R, '        raise RuntimeError("POC.6 is offline; network and database connections are forbidden")',
         "        return None"),
        (R, '    if STARTUP["extras"] != EXTRAS:', "    if False:"),
        (R, "        if self.expected is not None and found != self.expected:", "        if False:"),
        (R, "    if inputs != REAL:", "    if False:"),
        (R, '    if not path.is_relative_to(root) or len(path.relative_to(root).parts) < 2:',
         "    if not path.is_relative_to(root):"),
    ],
    "test_trial_runs_each_step_in_order_and_scores_the_offline_bars": [
        (R, '"met": slowest <= TIME_LIMIT_SECONDS}', '"met": slowest < TIME_LIMIT_SECONDS}'),
        (R, '        if len({record["output_sha256"] for record in records}) != 1:', "        if False:"),
        (R, "            if any(record[key] != prepared[key] for key in SAME_IN_EVERY_RUN):", "            if False:"),
        (R, "    for step in STEPS[1:]:\n        for repeat in range(1, RUNS + 1):",
         "    for step in STEPS[1:]:\n        for repeat in range(RUNS, 0, -1):"),
    ],
    "test_run_step_refuses_baskets_changed_after_prepare": [
        (R, '    if json_sha256(baskets) != prepared["baskets_sha256"]:', "    if False:"),
    ],
    "test_read_inputs_checks_alignment_and_topics": [
        (R, "    if set(topics) != set(ids):", "    if False:"),
    ],
}
FILES = {R: "poc/poc6_rules.py"}
COPIED = ("poc/poc6_rules.py", "poc/poc6-requirements.txt", "poc/poc6_env.sh", "poc/harness.py",
          "poc/poc3_clusters.py", "src/newsrec/data.py", "uv.lock", "tests/newsmlv2/test_poc_rules.py",
          "tests/newsmlv2/conftest.py")


def mutations(only: str | None = None) -> dict:
    test_path = ML / "tests/newsmlv2/test_poc_rules.py"
    tests = {node.name for node in ast.walk(ast.parse(test_path.read_text())) if isinstance(node, ast.FunctionDef)
             and node.name.startswith("test_")}
    if tests != MUTATIONS.keys():
        raise RuntimeError(f"every new test needs at least one targeted mutation: {sorted(tests ^ MUTATIONS.keys())}")
    if clashes := sorted(name for name in tests for other in tests if name != other and name in other):
        raise RuntimeError(f"pytest -k would also select longer test names: {clashes}")
    sources = {key: (ML / relative).read_text() for key, relative in FILES.items()}
    records = []
    with tempfile.TemporaryDirectory(prefix="newsbot-poc6-mutations-", dir="/tmp") as name:
        root = Path(name) / "ml"
        for relative in COPIED:
            (root / relative).parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(ML / relative, root / relative)
        environment = {**os.environ, "NEWS_ENV_FILE": "/nonexistent/x.env",
                       "PYTHONPATH": str(ML / "src"), "PYTHONDONTWRITEBYTECODE": "1"}
        command = [sys.executable, "-m", "pytest", "-c", str(ML / "pyproject.toml"),
                   str(root / "tests/newsmlv2/test_poc_rules.py"), "--tb=no", "-q", "-p", "no:cacheprovider",
                   f"--junitxml={root / 'mutation-result.xml'}"]
        clean = subprocess.run(command, cwd=ML, env=environment, capture_output=True, text=True)
        if clean.returncode:
            raise RuntimeError(f"the unmutated copy must pass first:\n{clean.stdout[-2000:]}")
        for test, variants in MUTATIONS.items():
            if only and only not in test:
                continue
            for variant, (key, old, new) in enumerate(variants, 1):
                if sources[key].count(old) != 1:
                    raise RuntimeError(f"mutation anchor missing or not unique: {test} variant {variant}")
                target = root / FILES[key]
                target.write_text(sources[key].replace(old, new, 1))
                completed = subprocess.run([*command, "-k", test], cwd=ML, env=environment, capture_output=True,
                                           text=True)
                target.write_text(sources[key])
                result_path = root / "mutation-result.xml"
                suites = list(ET.parse(result_path).getroot().iter("testsuite")) if result_path.exists() else []
                failures = sum(int(suite.get("failures", "0")) for suite in suites)
                errors = sum(int(suite.get("errors", "0")) for suite in suites)
                selected = sum(int(suite.get("tests", "0")) for suite in suites)
                result_path.unlink(missing_ok=True)
                if completed.returncode != 1 or errors or failures < 1 or selected < 1:
                    raise RuntimeError(f"mutation was not caught by {test} variant {variant}:\n"
                                       f"{completed.stdout[-1500:]}\n{completed.stderr[-1500:]}")
                records.append({"test": test, "variant": variant, "file": FILES[key], "failed_cases": failures,
                                "selected_cases": selected, "mutation_caught": True})
    return {"tests": len(tests), "tests_mutated": len({record["test"] for record in records}),
            "mutations": len(records), "caught": sum(record["mutation_caught"] for record in records),
            "only": only, "records": records, "temporary_files_removed": not Path(name).exists()}


def main() -> None:
    import poc6_rules as trial
    from threadpoolctl import threadpool_limits

    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("command", choices=("rehearse", "mutations"))
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--articles", type=int, default=50_000)
    parser.add_argument("--only", help="mutations: only the tests whose name has this text (a quick check, not evidence)")
    args = parser.parse_args()
    trial.require_no_env_file()
    if args.command == "rehearse":
        trial.require_extras()
    output = trial.output_directory(args.output)
    with trial.offline(), threadpool_limits(limits=trial.THREADS):
        result = rehearse(args.articles) if args.command == "rehearse" else mutations(args.only)
    output.parent.mkdir(parents=True, exist_ok=True)
    trial.save(output, {**result, "startup": trial.STARTUP})
    print(json.dumps({key: value for key, value in result.items() if key != "records"}, default=str))


if __name__ == "__main__":
    main()
