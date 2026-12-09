"""Independently recalculate POC.4 numbers and hashes. Never imports the trial module.

Use NEWS_ENV_FILE=/nonexistent/x.env uv run --no-sync python poc/poc4_verify.py <commit-folder>.
Only counts, numbers, booleans and SHA-256 values are printed; no article IDs or text.
"""

from __future__ import annotations

import hashlib
import json
import os
import sys
from collections import Counter, defaultdict
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent))
import harness  # noqa: E402
from newsrec.index import Index  # noqa: E402

SEED = 20261207
METHODS = ("tfidf", "svd", "neural")
TYPES = {"1x3": (1, 3), "1x6": (1, 6), "2x3": (2, 3),
         "3x1": (3, 1), "3x3": (3, 3), "3x6": (3, 6)}
NAMES = ("one_group", "ari", *(f"{method}_{name}" for method in METHODS for name in
          ("hits_today", "hits_new", "hits_delta", "coverage_today", "coverage_new", "coverage_delta")))


def sha(path: Path) -> str:
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def read(path: Path):
    return json.loads(path.read_text(encoding="utf-8"))


def ari(truth: list[str], predicted: list[int]) -> float:
    def pairs(counts):
        return sum(n * (n - 1) // 2 for n in counts)
    joint = pairs(Counter(zip(truth, predicted, strict=True)).values())
    first, second = pairs(Counter(truth).values()), pairs(Counter(predicted).values())
    total = len(truth) * (len(truth) - 1) // 2
    if not total:
        return 1.0
    expected = first * second / total
    denominator = (first + second) / 2 - expected
    return 1.0 if denominator == 0 else (joint - expected) / denominator


def inventory_and_pool(frozen: dict, pool: list[dict]) -> None:
    snapshot, labels = Path(frozen["snapshot"]), Path(frozen["labels"])
    inventory = harness.label_inventory(snapshot, labels)
    inventory.pop("training_ids")
    if inventory != frozen["details"]["inventory"]:
        raise AssertionError("independent inventory differs")
    index = Index(snapshot)
    rows = harness.read_labels(labels)
    protected = set().union(*(harness.identities(row) for row in rows if row["split"] == "test"))
    blocked = {index.groups[index.positions[value]] for value in protected if value in index.positions}
    expected_pool, excluded = [], Counter({key: 0 for key in frozen["details"]["exclusions"]})
    for row in rows:
        if row["split"] != "train":
            continue
        matching = harness.identities(row).intersection(index.positions)
        if not matching:
            excluded["unmatched_training_records"] += 1
            continue
        excluded["spare_alias_ids"] += len(matching) - 1
        value = row["article_id"] if row["article_id"] in matching else min(matching, key=index.positions.get)
        position = index.positions[value]
        reason = None
        if index.groups[position] in blocked:
            reason = "protected_groups"
        elif not index.has_features[position]:
            reason = "no_tfidf_features"
        elif np.count_nonzero(index.matrices["svd"][position]) == 0:
            reason = "zero_svd"
        elif np.count_nonzero(index.matrices["neural"][position]) == 0:
            reason = "zero_neural"
        if reason is not None:
            excluded[reason] += 1
        else:
            expected_pool.append({"id": value, "position": position, "group": index.groups[position],
                                  "publisher": index.rows[position]["publisher"], "topic": row["topic"]})
    expected_pool.sort(key=lambda row: row["position"])
    details = frozen["details"]
    if (expected_pool != pool or dict(excluded) != details["exclusions"]
            or details["eligible"] != len(pool) or details["snapshot_articles"] != len(index.rows)
            or details["snapshot_featureless"] != int((~index.has_features).sum())
            or details["widths"] != {name: matrix.shape[1] for name, matrix in index.matrices.items()}):
        raise AssertionError("independent eligible pool or exclusion counts differ")


def sampling_counts(root: Path, frozen: dict, by_id: dict) -> None:
    halves = read(root / "freeze/split.json")
    groups = [{by_id[value]["group"] for value in half} for half in halves]
    if set(halves[0]) & set(halves[1]) or groups[0] & groups[1] or set(halves[0] + halves[1]) != by_id.keys():
        raise AssertionError("split repeats or omits training stories or groups")
    sampling = frozen["sampling"]
    if sampling["stories"] != [len(half) for half in halves] or sampling["groups"] != [len(g) for g in groups]:
        raise AssertionError("split counts differ")
    audit = read(root / "freeze/sampling.json")
    for name, (topic_count, stories) in TYPES.items():
        available = []
        for half in halves:
            topic_groups = defaultdict(set)
            for value in half:
                topic_groups[by_id[value]["topic"]].add(by_id[value]["group"])
            available.append({topic for topic, ids in topic_groups.items() if len(ids) >= stories})
        eligible = available[0] & available[1]
        attempts = [row for row in audit if row["type"] == name]
        counts = Counter(row["outcome"] for row in attempts)
        expected = {"eligible_topics": len(eligible), "attempts": len(attempts),
                    "repeated_group": counts["repeated_group"], "duplicate_profile": counts["duplicate_profile"]}
        if sampling["types"][name] != expected:
            raise AssertionError("sampling attempt or exclusion counts differ")
        for side, half_name in enumerate(("tune", "check")):
            cases = [case for case in read(root / f"freeze/{half_name}.json") if case["type"] == name]
            accepted = sum(row["side"] == side and row["outcome"] == "accepted" for row in attempts)
            if accepted != len(cases) or len(cases) != frozen["rules"]["per_half"]:
                raise AssertionError("accepted profile count differs")
            for case in cases:
                labels = Counter(by_id[value]["topic"] for value in case["liked"])
                if (not set(case["liked"]).issubset(halves[side]) or not labels.keys() <= eligible
                        or sorted(labels.values()) != [stories] * topic_count):
                    raise AssertionError("profile violates its split or topic rule")


def recalculate(root: Path) -> dict:
    frozen = read(root / "freeze/freeze.json")
    pool = read(root / "freeze/pool.json")
    by_id = {row["id"]: row for row in pool}
    if len(by_id) != len(pool):
        raise AssertionError("pool repeats an article")
    inventory_and_pool(frozen, pool)
    sampling_counts(root, frozen, by_id)
    hashes = {}
    names = [*(f"freeze/{name}" for name in
               ("freeze.json", "pool.json", "split.json", "sampling.json", "tune.json", "check.json",
                "chosen-cut.json", "tune.started.json", "check.started.json")),
             "tune/result.json", "tune/observations.jsonl", "check/result.json", "check/observations.jsonl",
             "rehearsal.json", "mutations.json", "validation.txt"]
    for name in names:
        path = root / name
        if path.is_file():
            hashes[str(path.relative_to(root))] = sha(path)
    for name, expected in frozen["files"].items():
        if sha(root / "freeze" / name) != expected:
            raise AssertionError("frozen file hash differs")
    snapshot = Path(frozen["snapshot"])
    for name, expected in frozen["inputs"]["snapshot"].items():
        if sha(snapshot / name) != expected:
            raise AssertionError("snapshot hash differs")
    if sha(Path(frozen["labels"])) != frozen["inputs"]["labels_sha256"]:
        raise AssertionError("label-file hash differs")
    ml = Path(__file__).resolve().parents[1]
    for name, expected in frozen["startup"]["code_sha256"].items():
        if sha(ml / name) != expected:
            raise AssertionError("measured code hash differs")
    if sha(ml / "uv.lock") != frozen["startup"]["uv_lock_sha256"]:
        raise AssertionError("lock hash differs")
    output = {"hashes": hashes, "inputs": frozen["inputs"], "code": frozen["startup"]["code_sha256"],
              "details": frozen["details"], "sampling": frozen["sampling"], "phases": {}}
    liked_groups = []
    all_case_counts = Counter()
    for phase in ("tune", "check"):
        cases = read(root / f"freeze/{phase}.json")
        all_case_counts.update(case["type"] for case in cases)
        group_lists = [[by_id[value]["group"] for value in case["liked"]] for case in cases]
        if any(len(set(groups)) != len(groups) for groups in group_lists):
            raise AssertionError("a profile repeats a story group")
        liked_groups.append({group for groups in group_lists for group in groups})
        group_ids = sorted(liked_groups[-1])
        group_position = {group: i for i, group in enumerate(group_ids)}
        counts = np.random.default_rng(SEED).multinomial(
            len(group_ids), np.full(len(group_ids), 1 / len(group_ids)), size=frozen["rules"]["draws"])
        saved = read(root / f"{phase}/result.json")
        if (saved["startup"] != frozen["startup"] or saved["rules"] != frozen["rules"]
                or saved["freeze_sha256"] != sha(root / "freeze/freeze.json")
                or saved["cases"] != frozen["files"]):
            raise AssertionError("phase provenance differs")
        if sha(root / f"{phase}/observations.jsonl") != saved["observations_sha256"]:
            raise AssertionError("observations hash differs")
        cuts = frozen["rules"]["cuts"] if phase == "tune" else [saved["chosen_cut"]]
        data = {str(cut): [] for cut in cuts}
        one_group = 0
        with (root / f"{phase}/observations.jsonl").open(encoding="utf-8") as stream:
            for number, line in enumerate(stream):
                record, case = json.loads(line), cases[number]
                if record["case"] != number:
                    raise AssertionError("case order differs")
                truth = [by_id[value]["topic"] for value in case["liked"]]
                wanted = set(truth)
                blocked = {by_id[value]["group"] for value in case["liked"]}
                for cut in cuts:
                    trial = record["cuts"][str(cut)]
                    row = [float(len(set(trial["labels"])) == 1), ari(truth, trial["labels"])]
                    for method in METHODS:
                        pair = []
                        for arm in (record["today"], trial["new"]):
                            items = arm[method]
                            groups = [by_id[item[0]]["group"] for item in items]
                            if len(groups) != len(set(groups)) or set(groups) & blocked:
                                raise AssertionError("ranking repeats or includes a blocked group")
                            found = [by_id[item[0]]["topic"] for item in items]
                            pair.append((sum(topic in wanted for topic in found) / 5,
                                         len(wanted.intersection(found)) / len(wanted)))
                        row.extend([pair[0][0], pair[1][0], pair[1][0] - pair[0][0],
                                    pair[0][1], pair[1][1], pair[1][1] - pair[0][1]])
                        if row[0] == 1:
                            if record["today"][method] != trial["new"][method]:
                                raise AssertionError("one-group lists differ")
                            one_group += 1
                    data[str(cut)].append(row)
        if any(len(rows) != len(cases) for rows in data.values()):
            raise AssertionError("observation count differs")
        summaries = {}
        for cut, rows in data.items():
            values = np.asarray(rows)
            report = {}
            for name in TYPES:
                selected = [i for i, case in enumerate(cases) if case["type"] == name]
                if len(selected) != frozen["rules"]["per_half"]:
                    raise AssertionError("profile count differs")
                average = values[selected].mean(axis=0)
                bounds = None
                if float(cut) == saved["chosen_cut"]:
                    numerator = np.zeros((len(group_ids), len(NAMES)))
                    denominator = np.zeros(len(group_ids))
                    for i in selected:
                        for group in group_lists[i]:
                            index = group_position[group]
                            denominator[index] += 1 / len(group_lists[i])
                            numerator[index] += values[i] / len(group_lists[i])
                    weights = counts @ denominator
                    if np.any(weights == 0):
                        raise AssertionError("zero-weight bootstrap draw")
                    distribution = (counts @ numerator) / weights[:, None]
                    bounds = np.percentile(distribution, [2.5, 97.5], axis=0)
                report[name] = {"profiles": len(selected), **{
                    key: {"value": float(average[j]), "interval": None if bounds is None else bounds[:, j].tolist()}
                    for j, key in enumerate(NAMES)}}
            summaries[cut] = report
        def fixed_checks(summary):
            checks, coverage = [], []
            for name, (topics, _) in TYPES.items():
                entry = summary[name]["one_group" if topics == 1 else "ari"]
                checks.append((entry["value"], .95 if topics == 1 else .60))
                for method in METHODS:
                    checks.append((summary[name][f"{method}_hits_delta"]["value"],
                                   -.02 if topics == 1 else (-.05 if method == "tfidf" else -.03)))
                    if topics == 3:
                        entry = summary[name][f"{method}_coverage_delta"]
                        checks.append((entry["value"], .15))
                        coverage.append(entry)
            passed = [value >= bar or abs(value - bar) <= 1e-12 for value, bar in checks]
            return passed, coverage
        if phase == "tune":
            objectives = {}
            for cut, report in summaries.items():
                passed, coverage = fixed_checks(report)
                objectives[float(cut)] = (sum(passed), min(entry["value"] for entry in coverage), float(cut))
                point = saved["candidates"][cut]
                for name in TYPES:
                    for key in NAMES:
                        if abs(point[name][key]["value"] - report[name][key]["value"]) > 1e-12:
                            raise AssertionError("tuning candidate value differs")
            if max(objectives, key=objectives.get) != saved["chosen_cut"]:
                raise AssertionError("selected cut differs")
        report = summaries[str(saved["chosen_cut"])]
        for name in TYPES:
            for key in NAMES:
                for field in ("value", "interval"):
                    if not np.allclose(report[name][key][field], saved["summary"][name][key][field], atol=1e-12, rtol=0):
                        raise AssertionError("published value or interval differs")
        passed, coverage = fixed_checks(report)
        met = len(passed) == 33 and all(passed) and all(entry["interval"][0] > 0 for entry in coverage)
        if met != saved["gate"]["met"] or sum(passed) != saved["gate"]["fixed_met"]:
            raise AssertionError("Gate A differs")
        if saved["equalities"] != {"whole_snapshot": len(cases) * 3, "one_group": one_group}:
            raise AssertionError("equality counts differ")
        output["phases"][phase] = {"cut": saved["chosen_cut"], "profiles": len(cases),
            "fixed_met": sum(passed), "gate_met": met, "summary": report,
            "equalities": saved["equalities"], "elapsed_seconds": saved["elapsed_seconds"],
            "peak_memory_bytes": saved["peak_memory_bytes"]}
    if liked_groups[0] & liked_groups[1]:
        raise AssertionError("liked groups overlap")
    output["profiles_per_type"] = dict(all_case_counts)
    output["liked_group_overlap"] = 0
    choice = read(root / "freeze/chosen-cut.json")
    if (choice["cut"] != output["phases"]["tune"]["cut"] or choice["cut"] != output["phases"]["check"]["cut"]
            or choice["tune_result_sha256"] != sha(root / "tune/result.json")
            or read(root / "freeze/check.started.json")["cut_sha256"] != sha(root / "freeze/chosen-cut.json")):
        raise AssertionError("cut choice or reservation hashes differ")
    output["verified"] = True
    return output


def public_rows(result: dict) -> list[str]:
    def show(entry):
        low, high = entry["interval"]
        return f'{entry["value"]:.4f} [{low:.4f}, {high:.4f}]'
    lines = []
    for phase in ("tune", "check"):
        report = result["phases"][phase]
        lines.extend([
            f'**{"Tuning" if phase == "tune" else "Check"} half:** {report["profiles"]:,} profiles; '
            f'{report["fixed_met"]}/33 fixed checks met. Cut `{report["cut"]:.2f}`.',
            "| Type | One group | ARI | TF-IDF hit change | SVD hit change | Neural hit change | TF-IDF coverage gain | SVD coverage gain | Neural coverage gain |",
            "| --- | --- | --- | --- | --- | --- | --- | --- | --- |",
        ])
        for name, (topics, _) in TYPES.items():
            summary = report["summary"][name]
            cells = [name, show(summary["one_group"]), show(summary["ari"])]
            cells.extend(show(summary[f"{method}_hits_delta"]) for method in METHODS)
            cells.extend(show(summary[f"{method}_coverage_delta"]) if topics == 3 else "-" for method in METHODS)
            lines.append("| " + " | ".join(cells) + " |")
    return lines


def main() -> None:
    import argparse
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("root", type=Path)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--roadmap", action="store_true", help="also check that every generated results row is in the roadmap")
    args = parser.parse_args()
    if os.environ.get("NEWS_ENV_FILE") != "/nonexistent/x.env":
        raise RuntimeError("set NEWS_ENV_FILE=/nonexistent/x.env")
    root = args.root.resolve()
    allowed = Path(__file__).resolve().parents[1] / "artifacts/poc/poc-4"
    if not root.is_relative_to(allowed.resolve()) or root == allowed.resolve():
        raise ValueError("only a private POC.4 commit folder is allowed")
    result = recalculate(root)
    result["public_rows"] = public_rows(result)
    if args.roadmap:
        roadmap = (Path(__file__).resolve().parents[2] / "docs/project/roadmap.md").read_text(encoding="utf-8")
        if any(line not in roadmap for line in result["public_rows"]):
            raise AssertionError("a public result row differs from the independent calculation")
        result["public_rows_verified"] = True
    output = args.output.resolve()
    if not output.is_relative_to(root) or output == root:
        raise ValueError("verification output must be a new file within the private commit folder")
    with output.open("x", encoding="utf-8") as stream:
        json.dump(result, stream, sort_keys=True, indent=2, allow_nan=False)
        stream.write("\n")
    print(json.dumps({"verified": True, "phases": {name: {"cut": phase["cut"], "fixed_met": phase["fixed_met"],
          "gate_met": phase["gate_met"]} for name, phase in result["phases"].items()}}))


if __name__ == "__main__":
    main()
