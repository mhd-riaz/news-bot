"""Build a private, blinded POC.5 Trial B sheet from Trial A's frozen pairs.

Run from ml/ with NEWS_ENV_FILE=/nonexistent/x.env, after committing the code:
  uv run --no-sync python poc/poc5_trial_b.py \
    --source artifacts/poc/poc-5/6ba8335/trial \
    --output artifacts/poc/poc-5/<commit>/trial-b

The sheet, pair key and shown-story list are private local evidence. The sheet uses
headlines and the snapshot's short display text, never the full article text.
"""

from __future__ import annotations

import argparse
import csv
import hashlib
import importlib.util
import io
import json
import os
import subprocess
from collections import Counter
from pathlib import Path

import numpy as np

ML = Path(__file__).resolve().parents[1]
REPO = ML.parent
ALLOWED = ML / "artifacts/poc/poc-5"
SNAPSHOT = ML / "artifacts/recommender/poc-20261207T171019Z"
SEED = 20261210
GRADE_DATE = "2026-12-17"
BAND_EDGES = (0.0, 0.4, 0.5, 0.6, 0.7, 0.8, 0.9)
BAND_NAMES = ("[0.0, 0.4)", "[0.4, 0.5)", "[0.5, 0.6)", "[0.6, 0.7)",
              "[0.7, 0.8)", "[0.8, 0.9)", "[0.9, 1]")
BAND_POPULATIONS = (27, 1114, 6950, 4302, 2169, 1280, 1055)
BAND_SAMPLES = (27, 10, 28, 17, 9, 5, 4)
SHEET_FIELDS = ("pair_code", "headline_a", "publisher_a", "published_at_a", "display_a",
                "headline_b", "publisher_b", "published_at_b", "display_b", "grade", "note")
STORY_FIELDS = ("headline", "publisher", "published_at", "display")
FORMULA_STARTS = ("=", "+", "-", "@")


def load_frozen(source: Path, snapshot: Path) -> dict:
    spec = importlib.util.spec_from_file_location("poc5_frozen", Path(__file__).with_name("poc5_frozen.py"))
    if spec is None or spec.loader is None:
        raise RuntimeError("could not load the Trial A frozen-evidence checker")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module.load_frozen(source, snapshot=snapshot)


def file_sha256(path: Path) -> str:
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def canonical_pair(ids: list[str], left: int, right: int) -> tuple[str, str]:
    return tuple(sorted((ids[left], ids[right])))


def make_sample(loaded: dict, *, seed: int = SEED) -> list[dict]:
    ids, groups = loaded["ids"], loaded["groups"]
    together, separated = loaded["cogrouped"], loaded["separated"]
    if len(ids) != len(groups) or len(set(ids)) != len(ids):
        raise ValueError("the frozen story IDs and group assignments do not match")

    sizes = Counter(groups)
    if not sizes:
        raise ValueError("the frozen assignments have no stories")
    similarities = np.asarray(together["sim"], dtype=np.float64)
    if not np.isfinite(similarities).all() or (similarities < 0).any():
        raise ValueError("co-grouped cosine scores must be finite and non-negative")
    band_numbers = np.searchsorted(BAND_EDGES, similarities, side="right") - 1
    if (band_numbers < 0).any():
        raise ValueError("a co-grouped cosine score is below the first band")

    rng = np.random.default_rng(seed)
    selected: list[dict] = []
    used: set[tuple[str, str]] = set()
    population_sizes = []
    for band_number, (name, sample_size) in enumerate(zip(BAND_NAMES, BAND_SAMPLES, strict=True)):
        candidates = np.flatnonzero(band_numbers == band_number)
        population_size = len(candidates)
        population_sizes.append(population_size)
        if population_size < sample_size:
            raise ValueError(f"cosine band {name} has {population_size} pairs; needs {sample_size}")
        chosen = rng.choice(candidates, size=sample_size, replace=False)
        for index in chosen:
            left, right = int(together["i"][index]), int(together["j"][index])
            pair = canonical_pair(ids, left, right)
            if pair in used:
                raise ValueError("a co-grouped pair appears more than once in the frozen evidence")
            used.add(pair)
            selected.append({"category": "same_group", "band": name,
                             "population": population_size, "weight": population_size / sample_size,
                             "i": left, "j": right,
                             "cosine": float(similarities[index])})
    if tuple(population_sizes) != BAND_POPULATIONS:
        raise ValueError("the frozen cosine-band populations differ from the D25 decision")

    largest_size = max(sizes.values())
    largest_group_ids = {group for group, size in sizes.items() if size == largest_size}
    chain_candidates = []
    for left, right, score in zip(together["i"], together["j"], similarities, strict=True):
        left, right = int(left), int(right)
        if sizes[groups[left]] == largest_size and canonical_pair(ids, left, right) not in used:
            chain_candidates.append((float(score), canonical_pair(ids, left, right), left, right))
    chain_candidates.sort()
    if len(chain_candidates) < 20:
        raise ValueError("fewer than 20 unselected pairs remain inside the largest groups")
    for score, pair, left, right in chain_candidates[:20]:
        if pair in used or groups[left] not in largest_group_ids:
            raise ValueError("the chain-end selection contains an invalid or repeated pair")
        used.add(pair)
        selected.append({"category": "chain_end", "band": None, "population": None, "weight": None,
                         "i": left, "j": right, "cosine": score})

    apart_i, apart_j, apart_sim = separated["i"], separated["j"], separated["sim"]
    near_candidates = sorted(
        ((-float(score), canonical_pair(ids, int(left), int(right)), int(left), int(right))
         for left, right, score in zip(apart_i, apart_j, apart_sim, strict=True)),
        key=lambda item: (item[0], item[1]),
    )
    if len(near_candidates) < 20:
        raise ValueError("fewer than 20 compared-but-separated pairs are available")
    for negative_score, pair, left, right in near_candidates[:20]:
        if pair in used or groups[left] == groups[right]:
            raise ValueError("the near-miss selection contains an invalid or repeated pair")
        used.add(pair)
        selected.append({"category": "near_miss", "band": None, "population": None, "weight": None,
                         "i": left, "j": right, "cosine": -negative_score})

    if len(selected) != 140 or len(used) != 140:
        raise ValueError("Trial B must contain 140 different pairs")
    permutation = rng.permutation(len(selected))
    ordered = []
    for number, index in enumerate(permutation, start=1):
        item = selected[int(index)].copy()
        if rng.integers(0, 2):
            item["i"], item["j"] = item["j"], item["i"]
        item["pair_code"] = f"pair-{number:03}"
        ordered.append(item)
    return ordered


def read_display_rows(snapshot: Path, loaded: dict) -> dict[str, dict]:
    path = snapshot / "documents.jsonl"
    expected_hash = loaded["manifest"]["inputs"]["documents_sha256"]
    if file_sha256(path) != expected_hash:
        raise ValueError("the snapshot documents differ from the frozen Trial A input")
    rows = {}
    with path.open(encoding="utf-8") as stream:
        for line in stream:
            row = json.loads(line)
            story_id = row["id"]
            if story_id in rows:
                raise ValueError("the snapshot has duplicate story IDs")
            rows[story_id] = {
                "headline": str(row.get("title") or "").strip(),
                "publisher": str(row.get("publisher") or "").strip(),
                "published_at": str(row.get("published_at") or "").strip(),
                "display": str(row.get("display_text") or "").strip(),
            }
    if file_sha256(path) != expected_hash:
        raise ValueError("the snapshot documents changed while the grading sheet was read")
    if list(rows) != loaded["ids"] or any(not row["headline"] for row in rows.values()):
        raise ValueError("the snapshot's displayed stories do not match the frozen story IDs")
    return rows


def write_private(path: Path, contents: bytes) -> None:
    with path.open("xb") as stream:
        stream.write(contents)
    path.chmod(0o600)


def sheet_cell(value: str) -> str:
    """A spreadsheet reads a cell that starts with = + - @ (after any whitespace), a tab or a return as a formula. A leading quote makes it plain text."""
    if value.lstrip().startswith(FORMULA_STARTS) or value[:1] in ("\t", "\r"):
        return "'" + value
    return value


def sheet_story(story: dict, side: str) -> dict:
    return {f"{field}_{side}": sheet_cell(story[field]) for field in STORY_FIELDS}


def save_outputs(output: Path, loaded: dict, sample: list[dict], stories: dict[str, dict]) -> dict:
    resolved = output.resolve()
    if not resolved.is_relative_to(ALLOWED.resolve()) or resolved == ALLOWED.resolve():
        raise ValueError("Trial B output must stay under ml/artifacts/poc/poc-5/")
    if resolved.exists():
        raise FileExistsError(resolved)
    resolved.parent.mkdir(parents=True, exist_ok=True)
    resolved.mkdir(mode=0o700)

    shown_ids = sorted({story_id for item in sample for story_id in
                        (loaded["ids"][item["i"]], loaded["ids"][item["j"]])})
    key = []
    sheet_rows = []
    for item in sample:
        left_id, right_id = loaded["ids"][item["i"]], loaded["ids"][item["j"]]
        key.append({"pair_code": item["pair_code"], "category": item["category"], "band": item["band"],
                    "cosine": item["cosine"], "population": item["population"], "weight": item["weight"],
                    "story_ids": [left_id, right_id],
                    "group_ids": [loaded["groups"][item["i"]], loaded["groups"][item["j"]]]})
        left, right = stories[left_id], stories[right_id]
        sheet_rows.append({"pair_code": item["pair_code"], **sheet_story(left, "a"), **sheet_story(right, "b"),
                           "grade": "", "note": ""})

    text = io.StringIO(newline="")
    writer = csv.DictWriter(text, fieldnames=SHEET_FIELDS, lineterminator="\n")
    writer.writeheader()
    writer.writerows(sheet_rows)
    files = {
        "grade-sheet.csv": text.getvalue().encode("utf-8"),
        "grading-guide.txt": (
            "POC.5 Trial B: grade each pair as 2 (same event), 1 (related or a later development), "
            "or 0 (different). Leave grade blank if you cannot judge it; use note for a short reason. "
            "Keep pair_code unchanged. Category, cosine band, cosine score and sample weight are hidden. "
            "A leading ' on a cell is not part of the story text; it only stops a spreadsheet from "
            "reading the text as a formula. "
            f"Planned grading session: {GRADE_DATE}.\n"
        ).encode(),
        "pair-key.json": (json.dumps(key, ensure_ascii=False, sort_keys=True, indent=2) + "\n").encode(),
        "shown-story-ids.json": (json.dumps(shown_ids, ensure_ascii=False, indent=2) + "\n").encode(),
    }
    for name, contents in files.items():
        write_private(resolved / name, contents)
    (resolved).chmod(0o700)
    summary = {
        "grade_date": GRADE_DATE,
        "sampling_seed": SEED,
        "code_commit": loaded["code_commit"],
        "rule": loaded["rule"],
        "source_result_sha256": loaded["manifest"]["result_sha256"],
        "frozen_manifest_sha256": file_sha256(Path(loaded["manifest_path"])),
        "snapshot_documents_sha256": loaded["manifest"]["inputs"]["documents_sha256"],
        "bands": sample_band_summary(sample),
        "pair_counts": {"same_group": 100, "chain_ends": 20, "near_misses": 20, "unique_pairs": 140},
        "unique_stories": len(shown_ids),
        "files": {name: hashlib.sha256(contents).hexdigest() for name, contents in files.items()},
    }
    write_private(resolved / "manifest.json",
                  (json.dumps(summary, ensure_ascii=False, sort_keys=True, indent=2) + "\n").encode())
    return summary


def sample_band_summary(sample: list[dict]) -> list[dict]:
    same_group = [item for item in sample if item["category"] == "same_group"]
    return [{"band": name, "sample": sum(item["band"] == name for item in same_group),
             "population": next(item["population"] for item in same_group if item["band"] == name),
             "weight": next(item["weight"] for item in same_group if item["band"] == name)}
            for name in BAND_NAMES]


def ensure_clean() -> str:
    status = subprocess.run(["git", "status", "--porcelain"], cwd=REPO, check=True,
                            capture_output=True, text=True).stdout
    if status:
        raise RuntimeError("commit the Trial B code and use a clean worktree before sampling")
    return subprocess.run(["git", "rev-parse", "--short=7", "HEAD"], cwd=REPO, check=True,
                          capture_output=True, text=True).stdout.strip()


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", type=Path, default=ALLOWED / "6ba8335/trial")
    parser.add_argument("--snapshot", type=Path, default=SNAPSHOT)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    if os.environ.get("NEWS_ENV_FILE") != "/nonexistent/x.env":
        raise RuntimeError("set NEWS_ENV_FILE=/nonexistent/x.env")
    if args.snapshot.resolve() != SNAPSHOT.resolve():
        raise ValueError("Trial B must use the pinned POC.5 snapshot")
    source = args.source.resolve()
    if not source.is_relative_to(ALLOWED.resolve()) or source == ALLOWED.resolve():
        raise ValueError("Trial B can read only a private POC.5 artifact folder")
    commit = ensure_clean()
    loaded = load_frozen(source, args.snapshot)
    loaded["manifest_path"] = source / "frozen/frozen.json"
    loaded["code_commit"] = commit
    sample = make_sample(loaded)
    stories = read_display_rows(args.snapshot, loaded)
    output = args.output if args.output.is_absolute() else ML / args.output
    summary = save_outputs(output, loaded, sample, stories)
    print(json.dumps(summary, sort_keys=True))


if __name__ == "__main__":
    main()
