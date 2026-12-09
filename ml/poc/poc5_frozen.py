"""Load POC.5 Trial A's frozen populations for Trial B. Read-only; works at any commit; never imports the trial.

From ml/, with NEWS_ENV_FILE=/nonexistent/x.env:
  uv run --no-sync python poc/poc5_frozen.py <trial-folder> [--snapshot <snapshot-folder>]
It refuses a changed file, a frozen.json that does not match the saved result, selection or inputs (the
snapshot hash included), a selection that does not follow the fixed rule, and populations that disagree with
the frozen group list. It prints counts only and never writes. The command line reads only folders under
ml/artifacts/poc/poc-5/. The arrays hold positions in the pinned snapshot's documents.jsonl. Pass the
snapshot to get the story IDs: its hash is checked first and only the IDs are read.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
from pathlib import Path

import numpy as np

ALLOWED = Path(__file__).resolve().parents[1] / "artifacts/poc/poc-5"
ORDER = ("linkage-0.5", "dbscan-0.5", "linkage-0.6", "dbscan-0.6", "linkage-0.7", "dbscan-0.7")
MAX_GROUP = 30
POPULATIONS = {"candidate": ("i", "j", "sim"), "cogrouped": ("i", "j", "sim", "gap_us", "allowed")}


def sha(path: Path) -> str:
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def read(path: Path):
    return json.loads(path.read_text(encoding="utf-8"))


def array_sha(*arrays: np.ndarray) -> str:
    result = hashlib.sha256()
    for array in arrays:
        little = np.ascontiguousarray(array).astype(array.dtype.newbyteorder("<"), copy=False)
        result.update(f"{little.dtype.str}:{little.shape}".encode())
        result.update(little.tobytes())
    return result.hexdigest()


def pairs_sha(i: np.ndarray, j: np.ndarray, sim: np.ndarray) -> str:
    return array_sha(i.astype("<i4"), j.astype("<i4"), sim.astype("<f4"))


def fixed_selection(arms: dict) -> str | None:
    """The loosest eligible cut, average linkage first at one cut; none if no rule is eligible."""
    for name in ORDER:
        arm = arms.get(name)
        if arm and arm["status"] == "ok" and arm["identical_runs"] and arm["largest_group"] <= MAX_GROUP:
            return name
    return None


def sorted_unique_pairs(i: np.ndarray, j: np.ndarray) -> bool:
    if len(i) != len(j) or (len(i) and not (i < j).all()):
        return False
    order = np.lexsort((j, i))
    return bool((order == np.arange(len(i))).all()) and len(set(zip(i.tolist(), j.tolist(), strict=True))) == len(i)


def story_ids(snapshot: Path, documents_sha256: str) -> list[str]:
    """Story IDs in snapshot order, after the documents file's hash is checked. Article text is dropped."""
    path = snapshot / "documents.jsonl"
    if sha(path) != documents_sha256:
        raise ValueError("the snapshot differs from the one that was frozen")
    with path.open(encoding="utf-8") as stream:
        return [json.loads(line)["id"] for line in stream]


def load_frozen(folder: Path, *, snapshot: Path | None = None) -> dict:
    folder = Path(folder)
    frozen = folder / "frozen"
    manifest = read(frozen / "frozen.json")
    if (sha(folder / "result.json") != manifest["result_sha256"]
            or sha(folder / "selection.json") != manifest["selection_file_sha256"]):
        raise ValueError("the saved result or selection differs from the one that was frozen")
    result, selection, rule = read(folder / "result.json"), read(folder / "selection.json"), manifest["rule"]
    if (selection != manifest["selection"] or selection != result["selection"] or selection["selected"] != rule
            or result["selection_file_sha256"] != manifest["selection_file_sha256"]):
        raise ValueError("frozen.json does not match the saved selection")
    if not manifest["inputs"] == result["inputs"] == read(folder / "inputs/inputs.json"):
        raise ValueError("the frozen inputs differ from the saved result's inputs")
    if fixed_selection(result["arms"]) != rule:
        raise ValueError("the saved selection does not follow the fixed rule")
    arm = result["arms"][rule]
    if not arm["groups_sha256"] == manifest["groups_sha256"] == manifest["run_groups_sha256"]:
        raise ValueError("the frozen assignments differ from the selected rule's saved groups")
    if result["pairs"]["candidate_sha256"] != manifest["candidate_sha256"]:
        raise ValueError("the frozen candidate pairs differ from the saved result")
    if {path.name for path in frozen.iterdir()} - {"frozen.json"} != set(manifest["files"]):
        raise ValueError("the frozen folder holds other files than its manifest lists")
    for name, expected in manifest["files"].items():
        if sha(frozen / name) != expected:
            raise ValueError(f"a frozen file was changed: {name}")
    groups = json.loads((frozen / "groups.json").read_text(encoding="utf-8"))
    if hashlib.sha256(json.dumps(groups).encode()).hexdigest() != manifest["groups_sha256"]:
        raise ValueError("the frozen assignments differ from their recorded hash")
    populations = {name: {key: np.load(frozen / f"{name}_{key}.npy", allow_pickle=False) for key in keys}
                   for name, keys in POPULATIONS.items()}
    candidates, together = populations["candidate"], populations["cogrouped"]
    dense = {group: number for number, group in enumerate(dict.fromkeys(groups))}
    labels = np.array([dense[group] for group in groups])
    apart_mask = labels[candidates["i"]] != labels[candidates["j"]]
    apart = {key: candidates[key][apart_mask] for key in ("i", "j", "sim")}
    sizes = np.bincount(labels)
    if (not sorted_unique_pairs(candidates["i"], candidates["j"]) or not sorted_unique_pairs(together["i"], together["j"])
            or len({len(array) for array in together.values()}) != 1
            or pairs_sha(candidates["i"], candidates["j"], candidates["sim"]) != manifest["candidate_sha256"]
            or array_sha(together["i"].astype("<i4"), together["j"].astype("<i4"), together["sim"].astype("<f4"),
                         together["gap_us"].astype("<i8"), together["allowed"].astype("u1")) != manifest["cogrouped_sha256"]
            or pairs_sha(apart["i"], apart["j"], apart["sim"]) != manifest["separated_sha256"]
            or len(apart["i"]) != manifest["separated_pairs"] or len(together["i"]) != manifest["cogrouped_pairs"]
            or not (labels[together["i"]] == labels[together["j"]]).all()
            or int((sizes * (sizes - 1) // 2).sum()) != manifest["cogrouped_pairs"]):
        raise ValueError("the frozen populations are not consistent with the frozen assignments")
    loaded = {"rule": rule, "groups": groups, "candidate": candidates, "cogrouped": together, "separated": apart,
              "manifest": manifest}
    if snapshot is not None:
        ids = story_ids(Path(snapshot), manifest["inputs"]["documents_sha256"])
        where, first = {story: i for i, story in enumerate(ids)}, {}
        for position, group in enumerate(groups):
            first.setdefault(group, position)
        if len(ids) != len(groups) or any(where.get(group) != first[group] for group in first):
            raise ValueError("the frozen group IDs do not name each group by its first member in the snapshot")
        loaded["ids"] = ids
    return loaded


def main() -> None:
    if os.environ.get("NEWS_ENV_FILE") != "/nonexistent/x.env":
        raise RuntimeError("set NEWS_ENV_FILE=/nonexistent/x.env")
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawTextHelpFormatter)
    parser.add_argument("folder", type=Path)
    parser.add_argument("--snapshot", type=Path)
    args = parser.parse_args()
    if not args.folder.resolve().is_relative_to(ALLOWED.resolve()) or args.folder.resolve() == ALLOWED.resolve():
        raise ValueError("only a private POC.5 folder is allowed")
    loaded = load_frozen(args.folder, snapshot=args.snapshot)
    together = loaded["cogrouped"]
    print(json.dumps({"frozen_ok": True, "rule": loaded["rule"], "candidate_pairs": len(loaded["candidate"]["i"]),
                      "cogrouped_pairs": len(together["i"]),
                      "cogrouped_below_cosine_0.5": int((together["sim"].astype(np.float64) < 0.5).sum()),
                      "separated_pairs": len(loaded["separated"]["i"]), "story_ids_checked": "ids" in loaded}))


if __name__ == "__main__":
    main()
