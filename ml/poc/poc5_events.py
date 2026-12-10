"""POC.5 Trial A: same-event grouping on the saved fresh snapshot, offline, with no people.

From ml/, with NEWS_ENV_FILE=/nonexistent/x.env and uv run --no-sync python poc/poc5_events.py:
  trial --output artifacts/poc/poc-5/<commit>/trial
  freeze --source artifacts/poc/poc-5/<commit>/trial
  check-frozen --source artifacts/poc/poc-5/<commit>/trial
It reads saved snapshot files only (documents, manifest and groups.json). The documents file holds
article text; the existing grouping rules parse it in memory. No text is printed or saved here.
Every real output is private, under ml/artifacts/poc/poc-5/<commit>/, and no network is allowed.

Hash definitions, for the independent check: `array_sha256` hashes, for each array, the text
"<little-endian dtype>:<shape>" and then its C-order little-endian bytes. A group list is hashed as
sha256(json.dumps(list of group IDs)). A matrix is hashed as `array_sha256` of its shape (int64),
indptr (int64), indices (int64) and data (float32) after sorting each row's indices.
"""

from __future__ import annotations

import argparse
import contextlib
import hashlib
import json
import os
import resource
import socket
import statistics
import subprocess
import sys
import time
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Callable
from unittest.mock import patch

import numpy as np
from scipy import sparse
from scipy.cluster.hierarchy import fcluster, linkage
from scipy.sparse.csgraph import connected_components
from sklearn.cluster import DBSCAN
from threadpoolctl import threadpool_info, threadpool_limits

sys.path.insert(0, str(Path(__file__).resolve().parent))
import harness  # noqa: E402
from newsmlv2.dedup import TEMPLATE_HOURS, Doc, is_recurring_template  # noqa: E402
from newsrec.data import digest, documents, read_json  # noqa: E402
from newsrec.model import story_groups  # noqa: E402
from poc3_clusters import machine_details  # noqa: E402

HERE = Path(__file__).resolve()
ML = HERE.parents[1]
OUTPUT_ROOT = ML / "artifacts/poc/poc-5"
SNAPSHOT = ML / "artifacts/recommender/poc-20261207T171019Z"
DOCUMENT_SHA256 = "8a32304d5d9b7d404468aff717168643be4afb0af0821314beb8498649e6efe1"
SEED, ACCEPTANCE_SEED = 20261207, 20260823
THREADS, RUNS, BATCH = 4, 3, 64
CUTS = (0.7, 0.6, 0.5)  # cosine similarities; two stories are alike at or above the cut
FLOOR = min(CUTS)  # the loosest cut: candidate pairs are allowed pairs at or above it
TODAY_CUT = 0.90  # newsrec.model.story_groups
WINDOW_HOURS = 48
MICROSECOND = timedelta(microseconds=1)
EPOCH = datetime(1970, 1, 1, tzinfo=UTC)
WINDOW_US = timedelta(hours=WINDOW_HOURS) // MICROSECOND
GUARD_US = timedelta(hours=TEMPLATE_HOURS) // MICROSECOND
FORBIDDEN_DISTANCE = 1e9  # SciPy rejects infinity; with 20,000 stories no group holding one can reach 1
MAX_PIECE, MAX_GROUP, MIN_SAMPLES = 20_000, 30, 3
AUDIT_PER_PIECE, AUDIT_TOTAL = 64, 500_000
ARMS = tuple(f"{kind}-{cut:.1f}" for kind in ("linkage", "dbscan") for cut in CUTS)
SELECTION_ORDER = tuple(f"{kind}-{cut:.1f}" for cut in sorted(CUTS) for kind in ("linkage", "dbscan"))
STEPS = ("prepare", "pairs", "today", *ARMS)
ROW_FIELDS = ("id", "title", "publisher", "published_at", "date_verified")
LIBRARIES = (*harness.LIBRARIES, "threadpoolctl")
CODE = ("poc/poc5_events.py", "poc/harness.py", "poc/poc3_clusters.py",
        "src/newsrec/model.py", "src/newsmlv2/dedup.py", "src/newsrec/data.py")
LIMITS = [
    "One macOS machine and one fixed snapshot. The counts are exact for this snapshot and say nothing "
    "about new stories. Run time and peak memory come from 3 runs on a busy machine; they are not bars.",
    "The vectors are today's 20,000-word TF-IDF grouping vectors. Other vectors would give other groups.",
    "No pair was shown to a person, so no rule is known to group the same event. The human bars of "
    "Trial B are untested, and so is Trial C.",
    "DBSCAN can chain past a forbidden pair. The reports count the groups and pairs where that happened.",
    "Average linkage is exact inside each piece. A piece above the bound is refused, never approximated.",
    "The 3 times grouped-story bar belongs to Trial B and is only reported here.",
]
STARTUP = {**harness.provenance(*LIBRARIES), **machine_details(),
           "code_sha256": {name: digest(ML / name) for name in CODE},
           "uv_lock_sha256": digest(ML / "uv.lock"), "seed": SEED, "threads": THREADS}
SAME_IN_EVERY_RUN = ("commit", "code_sha256", "uv_lock_sha256", "python", *LIBRARIES,
                     "platform", "machine", "cpu_count", "seed", "threads")


def rules() -> dict:
    return {"seed": SEED, "threads": THREADS, "runs": RUNS, "batch": BATCH, "cuts": list(CUTS),
            "floor": FLOOR, "window_hours": WINDOW_HOURS, "guard_hours": TEMPLATE_HOURS,
            "today_cut": TODAY_CUT, "forbidden_distance": FORBIDDEN_DISTANCE,
            "max_piece": MAX_PIECE, "max_group": MAX_GROUP, "min_samples": MIN_SAMPLES,
            "arms": list(ARMS), "selection_order": list(SELECTION_ORDER),
            "linkage": "scipy average, fcluster distance at 1 - cut, exact inside connected pieces",
            "dbscan": "scikit-learn precomputed sparse, eps 1 - cut, stored zeros kept, noise alone"}


def require_no_env_file() -> None:
    value = os.environ.get("NEWS_ENV_FILE")
    if value != "/nonexistent/x.env" or Path(value).exists():
        raise RuntimeError("set NEWS_ENV_FILE=/nonexistent/x.env")


def require_development_seed() -> None:
    if SEED == ACCEPTANCE_SEED:
        raise RuntimeError("the acceptance seed must never be used in a POC")


def ensure_clean() -> None:
    if (STARTUP["code_changed_since_commit"] is not False
            or harness._git("status", "--porcelain") != ""
            or harness._git("rev-parse", "HEAD") != STARTUP["commit"]):
        raise RuntimeError("commit the code and use a clean, unchanged worktree")
    if any(digest(ML / name) != expected for name, expected in STARTUP["code_sha256"].items()):
        raise RuntimeError("code changed after process startup")


@contextlib.contextmanager
def offline():
    def refuse(*_args, **_kwargs):
        raise RuntimeError("POC.5 is offline; network and database connections are forbidden")

    with (patch.object(socket.socket, "connect", refuse),
          patch.object(socket.socket, "connect_ex", refuse),
          patch.object(socket, "create_connection", refuse)):
        yield


def private_path(path: Path) -> Path:
    path, root = path.resolve(), OUTPUT_ROOT.resolve()
    commit = STARTUP["commit"]
    if (not commit or not path.is_relative_to(root) or path == root
            or path.relative_to(root).parts[0] != commit[:7]):
        raise ValueError("output must be inside ml/artifacts/poc/poc-5/<current commit>/")
    return path


def output_directory(path: Path) -> Path:
    path = private_path(path)
    if path.exists():
        raise FileExistsError(path)
    return path


def save(path: Path, value: object) -> None:
    path = private_path(path)
    with path.open("x", encoding="utf-8") as stream:
        json.dump(value, stream, sort_keys=True, ensure_ascii=True, allow_nan=False)
        stream.write("\n")


def save_array(path: Path, array: np.ndarray) -> None:
    with private_path(path).open("xb") as stream:
        np.save(stream, array, allow_pickle=False)


def array_sha256(*arrays: np.ndarray) -> str:
    result = hashlib.sha256()
    for array in arrays:
        little = np.ascontiguousarray(array).astype(array.dtype.newbyteorder("<"), copy=False)
        result.update(f"{little.dtype.str}:{little.shape}".encode())
        result.update(little.tobytes())
    return result.hexdigest()


def matrix_sha256(matrix: sparse.csr_matrix) -> str:
    canonical = matrix.tocsr(copy=True)
    canonical.sort_indices()
    return array_sha256(np.array(canonical.shape, dtype="<i8"), canonical.indptr.astype("<i8"),
                        canonical.indices.astype("<i8"), canonical.data.astype("<f4"))


def groups_sha256(groups: list[str]) -> str:
    return hashlib.sha256(json.dumps(groups).encode()).hexdigest()


def pairs_sha256(i: np.ndarray, j: np.ndarray, sim: np.ndarray) -> str:
    return array_sha256(i.astype("<i4"), j.astype("<i4"), sim.astype("<f4"))


def peak_memory() -> int:
    """Highest memory this process has held, in bytes (macOS reports bytes, Linux kilobytes)."""
    peak = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
    return int(peak if sys.platform == "darwin" else peak * 1024)


def spread(values: list[float]) -> dict:
    return {"median": statistics.median(values), "min": min(values), "max": max(values), "runs": list(values)}


# --- stories, vectors and admission -----------------------------------------------------------------

class Stories:
    """The per-story facts the rules need. No article text is held."""

    def __init__(self, ids: list[str], publisher: np.ndarray, times: np.ndarray, has_features: np.ndarray,
                 date_ok: np.ndarray, eligible: np.ndarray, docs: list[Doc]):
        self.ids = ids
        self.publisher = publisher  # int32 code per story; equal codes mean equal `publisher` values
        self.times = times  # int64 microseconds since the epoch; 0 where the date is not usable
        self.has_features = has_features
        self.date_ok = date_ok
        self.eligible = eligible
        self.docs = docs  # for production's guard; no text, and no date unless the story is eligible

    @property
    def n(self) -> int:
        return len(self.ids)

    @property
    def publisher_count(self) -> int:
        return int(self.publisher.max()) + 1 if self.n else 0


def time_us(value: object) -> int | None:
    """Microseconds since the epoch for an ISO time with a time zone; None for anything else."""
    if not isinstance(value, str):
        return None
    try:
        moment = datetime.fromisoformat(value)
        if moment.utcoffset() is None:
            return None
        return (moment - EPOCH) // MICROSECOND
    except (ValueError, OverflowError):
        return None


def read_rows(snapshot: Path, *, expected_sha256: str | None = None,
              fields: tuple[str, ...] | None = None) -> list[dict]:
    """The snapshot's rows. With `fields`, only those are kept, so article text is dropped while reading."""
    path = snapshot / "documents.jsonl"
    if expected_sha256 is not None and digest(path) != expected_sha256:
        raise ValueError("the snapshot's documents differ from the pinned hash")
    if fields is None:
        return documents(snapshot)
    manifest = read_json(snapshot / "manifest.json")
    if digest(path) != manifest["documents_sha256"]:
        raise ValueError("article snapshot digest mismatch; do not mix or edit artifacts")
    rows = []
    with path.open(encoding="utf-8") as stream:
        for line in stream:
            row = json.loads(line)
            rows.append({name: row.get(name) for name in fields})
    if len(rows) != manifest["articles"] or len({row["id"] for row in rows}) != len(rows):
        raise ValueError("article snapshot count or ID uniqueness mismatch")
    return rows


def build_stories(rows: list[dict], matrix: sparse.csr_matrix) -> Stories:
    n = len(rows)
    if matrix.shape[0] != n:
        raise ValueError("the matrix needs one row per story")
    has_features = np.asarray(matrix.getnnz(axis=1) > 0)
    times = np.zeros(n, dtype=np.int64)
    date_ok = np.zeros(n, dtype=bool)
    for i, row in enumerate(rows):
        if row.get("date_verified") is True:
            moment = time_us(row.get("published_at"))
            if moment is not None:
                times[i], date_ok[i] = moment, True
    eligible = has_features & date_ok
    codes: dict = {}
    publisher = np.array([codes.setdefault(row["publisher"], len(codes)) for row in rows], dtype=np.int32)
    docs = [Doc(row["id"], "", row["publisher"],
                EPOCH + timedelta(microseconds=int(times[i])) if eligible[i] else None)
            for i, row in enumerate(rows)]
    return Stories([row["id"] for row in rows], publisher, times, has_features, date_ok, eligible, docs)


def exclusion_counts(stories: Stories) -> dict:
    featureless_only = int((~stories.has_features & stories.date_ok).sum())
    unverified_only = int((stories.has_features & ~stories.date_ok).sum())
    both = int((~stories.has_features & ~stories.date_ok).sum())
    return {"featureless_only": featureless_only, "unverified_date_only": unverified_only,
            "both": both, "total": featureless_only + unverified_only + both}


def forbidden_mask(stories: Stories, left: np.ndarray, right: np.ndarray) -> np.ndarray:
    """Pairs of eligible stories that are not allowed together. The same rule as the scalar test."""
    gap = np.abs(stories.times[left] - stories.times[right])
    return (gap > WINDOW_US) | ((stories.publisher[left] == stories.publisher[right]) & (gap > GUARD_US))


# --- candidate pairs ---------------------------------------------------------------------------------

def production_time(value: object) -> datetime | None:
    """The time exactly as production's grouping parses it; a made-up junk string is just None."""
    try:
        return datetime.fromisoformat(value) if value else None
    except ValueError:
        return None


def scan_pairs(rows: list[dict], matrix: sparse.csr_matrix, stories: Stories, *,
               batch: int = BATCH, floor: float = FLOOR) -> dict:
    """Every unique pair (i < j) with cosine at or above `floor`, dropped at the first failing test:
    a story is not eligible, more than 48 h apart, blocked by production's recurring-post guard.
    Also counts today's own funnel at its cut of 0.90, with the same comparisons as production."""
    n = stories.n
    today_docs = [Doc(row["id"], "", row["publisher"], production_time(row["published_at"])) for row in rows]
    counts = {"raw_pairs": 0, "dropped_ineligible": 0, "dropped_outside_window": 0,
              "dropped_by_guard": 0, "candidate_pairs": 0}
    today = {"pairs_at_or_above_cut": 0, "blocked_by_guard": 0, "blocked_by_title_words": 0, "passing": 0}
    transposed = matrix.T.tocsr()
    kept: list[tuple[np.ndarray, np.ndarray, np.ndarray]] = []
    for start in range(0, n, batch):
        product = (matrix[start:start + batch] @ transposed).tocoo()
        left = product.row.astype(np.int64) + start
        right = product.col.astype(np.int64)
        score = product.data
        upper = right > left
        left, right, score = left[upper], right[upper], score[upper]
        near = ~(score < np.float32(TODAY_CUT))
        for i, j in zip(left[near].tolist(), right[near].tolist(), strict=True):
            today["pairs_at_or_above_cut"] += 1
            if is_recurring_template(today_docs[i], today_docs[j]):
                today["blocked_by_guard"] += 1
                continue
            title_i, title_j = set(rows[i]["title"].lower().split()), set(rows[j]["title"].lower().split())
            if len(title_i & title_j) >= min(4, len(title_i), len(title_j)):
                today["passing"] += 1
            else:
                today["blocked_by_title_words"] += 1
        wide = score.astype(np.float64) >= floor
        left, right, score = left[wide], right[wide], score[wide]
        counts["raw_pairs"] += len(left)
        usable = stories.eligible[left] & stories.eligible[right]
        counts["dropped_ineligible"] += int((~usable).sum())
        left, right, score = left[usable], right[usable], score[usable]
        inside = np.abs(stories.times[left] - stories.times[right]) <= WINDOW_US
        counts["dropped_outside_window"] += int((~inside).sum())
        left, right, score = left[inside], right[inside], score[inside]
        blocked = np.fromiter((is_recurring_template(stories.docs[i], stories.docs[j])
                               for i, j in zip(left.tolist(), right.tolist(), strict=True)),
                              dtype=bool, count=len(left))
        counts["dropped_by_guard"] += int(blocked.sum())
        left, right, score = left[~blocked], right[~blocked], score[~blocked]
        order = np.lexsort((right, left))
        kept.append((left[order], right[order], score[order]))
        counts["candidate_pairs"] += len(left)
    if kept:
        i, j, sim = (np.concatenate([part[k] for part in kept]) for k in range(3))
    else:
        i, j, sim = np.empty(0, np.int64), np.empty(0, np.int64), np.empty(0, np.float32)
    return {"i": i.astype(np.int32), "j": j.astype(np.int32), "sim": sim.astype(np.float32),
            "counts": counts, "today": today}


def edges_at_cut(sim: np.ndarray) -> dict:
    return {f"{cut:.1f}": int((sim.astype(np.float64) >= cut).sum()) for cut in CUTS}


# --- the grouping rules ------------------------------------------------------------------------------

def canonical(labels: np.ndarray) -> np.ndarray:
    """Each story's group as the first position (in snapshot order) of its group."""
    _, first, inverse = np.unique(labels, return_index=True, return_inverse=True)
    return first[inverse.reshape(-1)].astype(np.int64)


def ids_for(stories: Stories, rep: np.ndarray) -> list[str]:
    return [stories.ids[r] for r in rep.tolist()]


def rep_from_ids(stories: Stories, groups: list[str]) -> np.ndarray:
    if len(groups) != stories.n:
        raise ValueError("a group list needs one entry per story")
    position = {story: i for i, story in enumerate(stories.ids)}
    try:
        return canonical(np.array([position[group] for group in groups], dtype=np.int64))
    except KeyError:
        raise ValueError("a group list names an unknown story") from None


def piece_distances(members: np.ndarray, matrix: sparse.csr_matrix, stories: Stories, *,
                    block: int = 256) -> np.ndarray:
    """SciPy's condensed distances for the stories `members` (ascending positions): `max(0, 1 - cosine)`
    for an allowed pair, even below the cut, and FORBIDDEN_DISTANCE for a forbidden pair."""
    m = len(members)
    rows = matrix[members].tocsr()
    columns = rows.T.tocsr()
    times, publisher = stories.times[members], stories.publisher[members]
    condensed = np.empty(m * (m - 1) // 2, dtype=np.float64)
    at = 0
    for first in range(0, m - 1, block):
        last = min(first + block, m - 1)
        scores = (rows[first:last] @ columns).toarray()
        for local, r in enumerate(range(first, last)):
            distance = np.maximum(0.0, 1.0 - scores[local, r + 1:].astype(np.float64))
            gap = np.abs(times[r + 1:] - times[r])
            distance[(gap > WINDOW_US) | ((publisher[r + 1:] == publisher[r]) & (gap > GUARD_US))] = FORBIDDEN_DISTANCE
            condensed[at:at + len(distance)] = distance
            at += len(distance)
    return condensed


def audit_pieces(members: np.ndarray, stories: Stories, rng: np.random.Generator, budget: int) -> int:
    """Check this piece's pairs, or a seeded sample of them, against production's guard."""
    m = len(members)
    allowed = min(AUDIT_PER_PIECE, budget)
    if m * (m - 1) // 2 <= allowed:
        chosen = [(a, b) for a in range(m) for b in range(a + 1, m)]
    else:
        chosen = [tuple(sorted(rng.choice(m, size=2, replace=False).tolist())) for _ in range(allowed)]
    for a, b in chosen:
        i, j = int(members[a]), int(members[b])
        forbidden = bool(forbidden_mask(stories, np.array([i]), np.array([j]))[0])
        scalar = (abs(int(stories.times[i]) - int(stories.times[j])) > WINDOW_US
                  or is_recurring_template(stories.docs[i], stories.docs[j]))
        if forbidden != scalar:
            raise RuntimeError("the vector pair test differs from production's guard")
    return len(chosen)


def average_linkage(matrix: sparse.csr_matrix, stories: Stories, ei: np.ndarray, ej: np.ndarray,
                    sim: np.ndarray, cut: float, *, max_piece: int = MAX_PIECE) -> dict:
    """Standard average linkage, exact inside each connected piece of the candidate graph."""
    n = stories.n
    keep = sim.astype(np.float64) >= cut
    ei, ej = ei[keep].astype(np.int64), ej[keep].astype(np.int64)
    graph = sparse.coo_matrix((np.ones(len(ei), dtype=np.int8), (ei, ej)), shape=(n, n)).tocsr()
    count, labels = connected_components(graph, directed=False)
    sizes = np.bincount(labels, minlength=count)
    pieces = np.flatnonzero(sizes >= 2)
    details = {"edges": int(len(ei)), "pieces": int(len(pieces)), "stories_in_pieces": int(sizes[pieces].sum()),
               "largest_piece": int(sizes.max()) if n else 0, "audited_pairs": 0}
    if details["largest_piece"] > max_piece:
        return {"status": "refused", "details": {**details, "bound": max_piece}}
    order = np.argsort(labels, kind="stable")  # ascending positions inside each piece
    starts = np.concatenate(([0], np.cumsum(sizes)))
    rep = np.arange(n, dtype=np.int64)
    rng = np.random.default_rng(SEED)
    for piece in pieces:
        members = order[starts[piece]:starts[piece + 1]]
        details["audited_pairs"] += audit_pieces(members, stories, rng, AUDIT_TOTAL - details["audited_pairs"])
        merged = fcluster(linkage(piece_distances(members, matrix, stories), method="average"),
                          t=1.0 - cut, criterion="distance")
        rep[members] = members[canonical(merged)]
    return {"status": "ok", "rep": rep, "details": details}


def dbscan_groups(n: int, ei: np.ndarray, ej: np.ndarray, sim: np.ndarray, cut: float, *,
                  min_samples: int = MIN_SAMPLES) -> dict:
    """scikit-learn DBSCAN on a sparse graph of the candidate pairs at or above `cut`.

    Stored zeros stay (identical stories are neighbours), each story counts itself, and a noise story
    is a group of one. A border story joins the first cluster that reaches it, in snapshot order."""
    keep = sim.astype(np.float64) >= cut
    i, j = ei[keep].astype(np.int64), ej[keep].astype(np.int64)
    distance = np.maximum(0.0, 1.0 - sim[keep].astype(np.float64))
    rows, columns, data = (np.concatenate(pair) for pair in ((i, j), (j, i), (distance, distance)))
    order = np.lexsort((columns, data, rows))
    rows, columns, data = rows[order], columns[order], data[order]
    indptr = np.zeros(n + 1, dtype=np.int64)
    np.cumsum(np.bincount(rows, minlength=n), out=indptr[1:])
    graph = sparse.csr_matrix((data, columns, indptr), shape=(n, n))
    model = DBSCAN(eps=1.0 - cut, min_samples=min_samples, metric="precomputed").fit(graph)
    labels = model.labels_.astype(np.int64)
    noise = labels < 0
    labels[noise] = n + np.flatnonzero(noise)
    details = {"edges": int(len(i)), "core_stories": int(len(model.core_sample_indices_)),
               "noise_stories": int(noise.sum()), "clusters": int(len(set(labels[~noise].tolist())))}
    return {"status": "ok", "rep": canonical(labels), "details": details}


def today_rule(rows: list[dict], matrix: sparse.csr_matrix) -> list[str]:
    with threadpool_limits(limits=THREADS):
        return story_groups(rows, matrix)


def run_arm(arm: str, matrix: sparse.csr_matrix, stories: Stories, pairs: dict, *,
            max_piece: int = MAX_PIECE) -> dict:
    kind, cut = arm.split("-")
    if kind == "linkage":
        return average_linkage(matrix, stories, pairs["i"], pairs["j"], pairs["sim"], float(cut), max_piece=max_piece)
    return dbscan_groups(stories.n, pairs["i"], pairs["j"], pairs["sim"], float(cut))


# --- what every rule records -------------------------------------------------------------------------

def size_table(sizes: np.ndarray) -> dict:
    grouped = sizes[sizes >= 2]
    edges = ((2, 2), (3, 3), (4, 4), (5, 5), (6, 10), (11, 30), (31, None))
    return {(f"{low}" if low == high else f"{low}-{high}" if high else f"{low}+"):
            int(((grouped >= low) & (grouped <= (high if high else grouped.max(initial=0)))).sum())
            for low, high in edges}


def group_metrics(rep: np.ndarray, stories: Stories) -> dict:
    n = stories.n
    sizes = np.bincount(rep, minlength=n)
    wide = sizes[rep] >= 3
    keys = np.unique(rep[wide].astype(np.int64) * max(stories.publisher_count, 1)
                     + stories.publisher[wide].astype(np.int64))
    distinct = np.bincount(keys // max(stories.publisher_count, 1), minlength=n)
    return {"groups": int((sizes > 0).sum()), "grouped_stories": int(sizes[sizes >= 2].sum()),
            "largest_group": int(sizes.max(initial=0)), "groups_with_3_publishers": int((distinct >= 3).sum()),
            "size_table": size_table(sizes)}


def forbidden_report(rep: np.ndarray, stories: Stories) -> dict:
    """Groups that hold a forbidden pair of eligible stories. Pairs with an excluded story are not judged."""
    order = np.argsort(rep, kind="stable")
    boundaries = np.concatenate(([0], np.flatnonzero(np.diff(rep[order])) + 1, [len(rep)]))
    groups = pairs = judged = unjudged = 0
    for low, high in zip(boundaries[:-1], boundaries[1:], strict=True):
        members = order[low:high]
        if len(members) < 2:
            continue
        usable = members[stories.eligible[members]]
        total = len(members) * (len(members) - 1) // 2
        checked = len(usable) * (len(usable) - 1) // 2
        unjudged += total - checked
        judged += checked
        found = sum(int(forbidden_mask(stories, np.full(len(usable) - 1 - r, usable[r]), usable[r + 1:]).sum())
                    for r in range(len(usable) - 1))
        pairs += found
        groups += found > 0
    return {"groups_with_forbidden_pair": int(groups), "forbidden_pairs": int(pairs),
            "pairs_judged": int(judged), "pairs_with_excluded_story": int(unjudged)}


def kept_together(today_rep: np.ndarray, rep: np.ndarray) -> dict:
    """How much of today's grouping a rule keeps: pairs, stories and whole groups."""
    n = len(rep)
    today_sizes, sizes = np.bincount(today_rep, minlength=n), np.bincount(rep, minlength=n)
    grouped = today_sizes[today_rep] >= 2
    cells, counts = np.unique(today_rep[grouped].astype(np.int64) * n + rep[grouped], return_counts=True)
    whole = np.bincount(cells // n, minlength=n) == 1
    return {"today_pairs": int((today_sizes * (today_sizes - 1) // 2).sum()),
            "pairs_kept_together": int((counts * (counts - 1) // 2).sum()),
            "today_grouped_stories": int(grouped.sum()),
            "stories_still_grouped": int((sizes[rep[grouped]] >= 2).sum()),
            "today_groups": int((today_sizes >= 2).sum()),
            "groups_kept_whole": int(((today_sizes >= 2) & whole).sum())}


# --- steps, each in its own process ------------------------------------------------------------------

def child_record(step: str, repeat: int, seconds: float, before: int, inputs: dict) -> dict:
    return {"step": step, "repeat": repeat, "seconds": seconds,
            "peak_memory_bytes": peak_memory(), "peak_memory_before_bytes": before,
            "thread_pools": [{key: pool[key] for key in ("internal_api", "num_threads")} for pool in threadpool_info()],
            "inputs": inputs, "startup": STARTUP}


def timed(call: Callable[[], object]) -> tuple[object, float, int]:
    """The call's value, its seconds, and the peak memory held before it started."""
    before = peak_memory()
    started = time.perf_counter()
    value = call()
    return value, time.perf_counter() - started, before


def save_groups(path: Path, groups: list[str]) -> None:
    with private_path(path).open("x", encoding="utf-8") as stream:
        stream.write(json.dumps(groups))


def load_matrix(output: Path, inputs: dict) -> sparse.csr_matrix:
    matrix = sparse.load_npz(output / "inputs/matrix.npz").tocsr()
    if matrix.dtype != np.float32 or matrix_sha256(matrix) != inputs["matrix_sha256"]:
        raise ValueError("the saved matrix differs from the prepared inputs")
    return matrix


def load_pairs(output: Path, expected: str | None = None) -> dict:
    folder = output / "runs/pairs/r1"
    arrays = {name: np.load(folder / f"candidate_{name}.npy", allow_pickle=False) for name in ("i", "j", "sim")}
    recorded = read_json(folder / "result.json")["candidate_sha256"]
    if pairs_sha256(arrays["i"], arrays["j"], arrays["sim"]) != recorded or expected not in (None, recorded):
        raise ValueError("the saved candidate pairs differ from their recorded hash")
    return {**arrays, "sha256": recorded}


def prepare(snapshot: Path, output: Path, *, expected_sha256: str | None = DOCUMENT_SHA256) -> dict:
    before, started = peak_memory(), time.perf_counter()
    rows = read_rows(snapshot, expected_sha256=expected_sha256)
    matrix = harness.grouping_matrix(rows)
    seconds = time.perf_counter() - started
    folder = private_path(output / "inputs")
    folder.mkdir(parents=True)
    with (folder / "matrix.npz").open("xb") as stream:
        sparse.save_npz(stream, matrix, compressed=False)
    stories = build_stories(rows, matrix)
    inputs = {"snapshot": snapshot.name, "documents_sha256": digest(snapshot / "documents.jsonl"),
              "saved_groups_sha256": digest(snapshot / "groups.json"), "matrix_sha256": matrix_sha256(matrix),
              "matrix": {"rows": matrix.shape[0], "columns": matrix.shape[1], "nnz": int(matrix.nnz),
                         "dtype": str(matrix.dtype)},
              "stories": stories.n, "publishers": stories.publisher_count, "exclusions": exclusion_counts(stories)}
    result = {**child_record("prepare", 1, seconds, before, {}), "outputs": inputs}
    save(folder / "inputs.json", inputs)
    save(folder / "result.json", result)
    return result


def run_step(snapshot: Path, output: Path, step: str, repeat: int, *,
             expected_sha256: str | None = DOCUMENT_SHA256, max_piece: int = MAX_PIECE) -> dict:
    require_no_env_file()
    require_development_seed()
    ensure_clean()
    output = private_path(output)
    if step == "prepare":
        return prepare(snapshot, output, expected_sha256=expected_sha256)
    if step not in STEPS or repeat < 1:
        raise ValueError(f"unknown step {step!r} or repeat {repeat}")
    folder = private_path(output / "runs" / step / f"r{repeat}")
    if folder.exists():
        raise FileExistsError(folder)
    inputs = read_json(output / "inputs/inputs.json")
    if digest(snapshot / "documents.jsonl") != inputs["documents_sha256"]:
        raise ValueError("the snapshot's documents differ from the prepared inputs")
    folder.mkdir(parents=True)
    if step == "today":
        rows = read_rows(snapshot, expected_sha256=inputs["documents_sha256"])
        matrix = load_matrix(output, inputs)
        groups, seconds, before = timed(lambda: today_rule(rows, matrix))
        if digest(snapshot / "groups.json") != inputs["saved_groups_sha256"] or groups != read_json(snapshot / "groups.json"):
            raise RuntimeError("today's rule does not reproduce the saved groups: it is not proven")
        save_groups(folder / "groups.json", groups)
        extra = {"status": "ok", "function": f"{story_groups.__module__}.{story_groups.__qualname__}",
                 "reproduces_saved_groups": True, "groups_sha256": groups_sha256(groups)}
    else:
        rows = read_rows(snapshot, expected_sha256=inputs["documents_sha256"], fields=ROW_FIELDS)
        matrix = load_matrix(output, inputs)
        stories = build_stories(rows, matrix)
        if step == "pairs":
            found, seconds, before = timed(lambda: scan_pairs(rows, matrix, stories))
            if repeat == 1:
                for name in ("i", "j", "sim"):
                    save_array(folder / f"candidate_{name}.npy", found[name])
            extra = {"counts": found["counts"], "today": found["today"], "edges_at_cut": edges_at_cut(found["sim"]),
                     "candidate_sha256": pairs_sha256(found["i"], found["j"], found["sim"])}
        else:
            pairs = load_pairs(output)
            outcome, seconds, before = timed(lambda: run_arm(step, matrix, stories, pairs, max_piece=max_piece))
            extra = {"status": outcome["status"], "details": outcome["details"], "candidate_sha256": pairs["sha256"]}
            if outcome["status"] == "ok":
                groups = ids_for(stories, outcome["rep"])
                save_groups(folder / "groups.json", groups)
                extra["groups_sha256"] = groups_sha256(groups)
    result = {**child_record(step, repeat, seconds, before, inputs), **extra}
    save(folder / "result.json", result)
    return result


def run_child(snapshot: Path, output: Path, step: str, repeat: int) -> None:
    command = [sys.executable, str(HERE), "run", step, "--snapshot", str(snapshot),
               "--output", str(output), "--repeat", str(repeat)]
    completed = subprocess.run(command, env={**os.environ, "NEWS_ENV_FILE": "/nonexistent/x.env"},
                               capture_output=True, text=True)
    if completed.returncode:
        message = f"child failed: {step} run {repeat}"
        try:
            log = output_directory(output / f"{step}-r{repeat}.stderr.txt")
        except (ValueError, FileExistsError):
            raise RuntimeError(f"{message}; no log was written, as its path is not a new private path") from None
        log.write_text(completed.stderr, encoding="utf-8")
        raise RuntimeError(f"{message}; details in {log}")


# --- scoring ---------------------------------------------------------------------------------------

def child_results(output: Path, step: str) -> list[dict]:
    results = []
    for repeat in range(1, RUNS + 1):
        path = output / "runs" / step / f"r{repeat}" / "result.json"
        if not path.is_file():
            raise ValueError(f"missing run: {step} run {repeat}")
        results.append(read_json(path))
    return results


def check_children(runs: list[dict], reference: dict, inputs: dict) -> None:
    for run in runs:
        if run["startup"].get("code_changed_since_commit") is not False:
            raise RuntimeError(f"a child ran from uncommitted code: {run['step']}")
        if any(run["startup"][key] != reference[key] for key in SAME_IN_EVERY_RUN):
            raise RuntimeError(f"a child came from different code or libraries: {run['step']}")
        if run["inputs"] != inputs:
            raise RuntimeError(f"a child used different inputs: {run['step']}")


def resources(runs: list[dict]) -> dict:
    return {"seconds": spread([run["seconds"] for run in runs]),
            "peak_memory_bytes": spread([run["peak_memory_bytes"] for run in runs]),
            "peak_memory_before_bytes": spread([run["peak_memory_before_bytes"] for run in runs])}


def select_rule(table: dict) -> dict:
    """The loosest eligible cut; at one cut average linkage comes first. The ratio is only reported."""
    rows, selected = [], None
    for name in SELECTION_ORDER:
        entry = table.get(name)
        reasons = []
        if entry is None or entry["status"] != "ok":
            reasons.append("not run")
        elif not entry["identical_runs"]:
            reasons.append("the 3 runs gave different groups")
        elif entry["largest_group"] > MAX_GROUP:
            reasons.append(f"largest group {entry['largest_group']} is above {MAX_GROUP}")
        rows.append({"rule": name, "eligible": not reasons, "reasons": reasons,
                     "largest_group": entry.get("largest_group") if entry else None,
                     "ratio_to_today": entry.get("ratio_to_today") if entry else None})
        if not reasons and selected is None:
            selected = name
    return {"order": list(SELECTION_ORDER), "max_group": MAX_GROUP, "table": rows, "selected": selected,
            "outcome": "selected" if selected else "not met"}


def aggregate(output: Path, snapshot: Path, *, expected_sha256: str | None = DOCUMENT_SHA256) -> dict:
    """Score every saved run. The same code serves the trial and a later check."""
    inputs = read_json(output / "inputs/inputs.json")
    prepared = read_json(output / "inputs/result.json")
    reference = prepared["startup"]
    matrix = load_matrix(output, inputs)
    rows = read_rows(snapshot, expected_sha256=expected_sha256, fields=ROW_FIELDS)
    if digest(snapshot / "documents.jsonl") != inputs["documents_sha256"]:
        raise ValueError("the snapshot's documents differ from the prepared inputs")
    stories = build_stories(rows, matrix)
    if exclusion_counts(stories) != inputs["exclusions"]:
        raise ValueError("the exclusion counts differ from the prepared inputs")
    pair_runs = child_results(output, "pairs")
    check_children([prepared], reference, {})
    check_children(pair_runs, reference, inputs)
    if any({key: run[key] for key in ("counts", "today", "edges_at_cut", "candidate_sha256")}
           != {key: pair_runs[0][key] for key in ("counts", "today", "edges_at_cut", "candidate_sha256")}
           for run in pair_runs):
        raise RuntimeError("the candidate pairs differ between runs")
    pairs = load_pairs(output, pair_runs[0]["candidate_sha256"])

    def load_rule(name: str, runs: list[dict]) -> dict:
        check_children(runs, reference, inputs)
        if len({run["status"] for run in runs}) != 1:
            raise RuntimeError(f"{name}: runs differ in status")
        entry = {"status": runs[0]["status"], **resources(runs), "details": runs[0].get("details")}
        if any(run.get("candidate_sha256", pairs["sha256"]) != pairs["sha256"] for run in runs):
            raise RuntimeError(f"{name}: a run used other candidate pairs")
        if entry["status"] != "ok":
            entry["identical_runs"] = len({json.dumps(run["details"], sort_keys=True) for run in runs}) == 1
            return entry
        saved = [json.loads((output / "runs" / name / f"r{repeat}" / "groups.json").read_text(encoding="utf-8"))
                 for repeat in range(1, RUNS + 1)]
        if any(groups_sha256(groups) != run["groups_sha256"] for groups, run in zip(saved, runs, strict=True)):
            raise RuntimeError(f"{name}: a saved group list differs from its recorded hash")
        entry["identical_runs"] = len({run["groups_sha256"] for run in runs}) == 1
        entry["groups_sha256"] = runs[0]["groups_sha256"]
        entry["rep"] = rep_from_ids(stories, saved[0])
        if ids_for(stories, entry["rep"]) != saved[0]:
            raise RuntimeError(f"{name}: a group is not named by its first member")
        return entry

    today_runs = child_results(output, "today")
    if not all(run["reproduces_saved_groups"] and run["function"] == "newsrec.model.story_groups"
               for run in today_runs):
        raise RuntimeError("today's arm is not production story_groups reproducing the saved groups")
    table = {"today": {**load_rule("today", today_runs), "function": today_runs[0]["function"],
                       "reproduces_saved_groups": True}}
    for name in ARMS:
        table[name] = load_rule(name, child_results(output, name))
    today_rep = table["today"]["rep"]
    today_grouped = group_metrics(today_rep, stories)["grouped_stories"]
    for name, entry in table.items():
        if entry["status"] != "ok":
            continue
        entry.update(group_metrics(entry["rep"], stories))
        entry["forbidden"] = forbidden_report(entry["rep"], stories)
        if name != "today":
            entry["ratio_to_today"] = entry["grouped_stories"] / today_grouped if today_grouped else None
            entry["kept_from_today"] = kept_together(today_rep, entry["rep"])
            entry["seconds_with_pair_build_median"] = (entry["seconds"]["median"]
                                                       + statistics.median(run["seconds"] for run in pair_runs))
    for entry in table.values():
        entry.pop("rep", None)
    today = table.pop("today")
    today["funnel"] = pair_runs[0]["today"]
    selection = select_rule(table)
    return {"measured": {key: reference[key] for key in SAME_IN_EVERY_RUN}, "inputs": inputs,
            "pairs": {"counts": pair_runs[0]["counts"], "edges_at_cut": pair_runs[0]["edges_at_cut"],
                      "candidate_sha256": pair_runs[0]["candidate_sha256"], **resources(pair_runs)},
            "today": today, "arms": table, "selection": selection}


def trial(snapshot: Path, output: Path, *, spawn: Callable[..., None] = run_child,
          expected_sha256: str | None = DOCUMENT_SHA256) -> dict:
    """Every step in its own process, three times, and then one scoring pass and the selection."""
    require_no_env_file()
    require_development_seed()
    ensure_clean()
    output = output_directory(output)
    output.mkdir(parents=True)
    spawn(snapshot, output, "prepare", 1)
    for repeat in range(1, RUNS + 1):
        spawn(snapshot, output, "pairs", repeat)
        rest = ["today", *ARMS]
        turn = (repeat - 1) % len(rest)
        for step in rest[turn:] + rest[:turn]:
            spawn(snapshot, output, step, repeat)
            print(f"completed {step} run {repeat}", flush=True)
    result = aggregate(output, snapshot, expected_sha256=expected_sha256)
    if {key: STARTUP[key] for key in SAME_IN_EVERY_RUN} != result["measured"]:
        raise RuntimeError("the runs did not come from this process's code")
    ensure_clean()
    save(output / "selection.json", result["selection"])
    result = {**result, "rules": rules(), "limits": LIMITS, "startup": STARTUP,
              "selection_file_sha256": digest(output / "selection.json")}
    save(output / "result.json", result)
    return result


# --- freeze for Trial B ------------------------------------------------------------------------------

def co_grouped_pairs(rep: np.ndarray, matrix: sparse.csr_matrix, stories: Stories) -> dict:
    """Every pair that shares a final group, with its cosine, gap and whether it is allowed."""
    order = np.argsort(rep, kind="stable")
    boundaries = np.concatenate(([0], np.flatnonzero(np.diff(rep[order])) + 1, [len(rep)]))
    left_all, right_all, sim_all = [], [], []
    for low, high in zip(boundaries[:-1], boundaries[1:], strict=True):
        members = order[low:high]
        for r in range(len(members) - 1):
            later = members[r + 1:]
            left_all.append(np.full(len(later), members[r], dtype=np.int64))
            right_all.append(later.astype(np.int64))
            sim_all.append(np.asarray((matrix[members[r]] @ matrix[later].T).todense(), dtype=np.float32).ravel())
    if not left_all:
        left, right, sim = np.empty(0, np.int64), np.empty(0, np.int64), np.empty(0, np.float32)
    else:
        left, right, sim = np.concatenate(left_all), np.concatenate(right_all), np.concatenate(sim_all)
    order = np.lexsort((right, left))
    left, right, sim = left[order], right[order], sim[order]
    usable = stories.eligible[left] & stories.eligible[right]
    gap = np.where(usable, np.abs(stories.times[left] - stories.times[right]), -1).astype(np.int64)
    allowed = usable.copy()
    allowed[usable] = ~forbidden_mask(stories, left[usable], right[usable])
    return {"i": left.astype(np.int32), "j": right.astype(np.int32), "sim": sim, "gap_us": gap, "allowed": allowed}


def cogrouped_sha256(populated: dict) -> str:
    return array_sha256(populated["i"].astype("<i4"), populated["j"].astype("<i4"), populated["sim"].astype("<f4"),
                        populated["gap_us"].astype("<i8"), populated["allowed"].astype("u1"))


def separated_pairs(rep: np.ndarray, candidates: dict) -> dict:
    """The candidate pairs that were compared but whose stories ended in different groups."""
    apart = rep[candidates["i"]] != rep[candidates["j"]]
    return {name: candidates[name][apart] for name in ("i", "j", "sim")}


def verified_selection(source: Path) -> dict:
    selection = read_json(source / "selection.json")
    result = read_json(source / "result.json")
    if (digest(source / "selection.json") != result["selection_file_sha256"] or selection != result["selection"]
            or selection != select_rule(result["arms"])):
        raise ValueError("the saved selection was changed or does not follow the fixed rule")
    return selection


def freeze(source: Path, snapshot: Path, *, expected_sha256: str | None = DOCUMENT_SHA256) -> dict:
    require_no_env_file()
    require_development_seed()
    ensure_clean()
    source = private_path(source)
    selection = verified_selection(source)
    if selection["selected"] is None:
        raise RuntimeError("no rule is eligible: nothing is frozen and no fallback is chosen")
    frozen = source / "frozen"
    if frozen.exists():
        raise FileExistsError(frozen)
    scored = aggregate(source, snapshot, expected_sha256=expected_sha256)
    if scored["selection"] != selection or scored["inputs"] != read_json(source / "result.json")["inputs"]:
        raise ValueError("the saved runs no longer give the saved selection")
    name = selection["selected"]
    inputs = scored["inputs"]
    matrix = load_matrix(source, inputs)
    rows = read_rows(snapshot, expected_sha256=inputs["documents_sha256"], fields=ROW_FIELDS)
    stories = build_stories(rows, matrix)
    groups = json.loads((source / "runs" / name / "r1" / "groups.json").read_text(encoding="utf-8"))
    rep = rep_from_ids(stories, groups)
    candidates = load_pairs(source, scored["pairs"]["candidate_sha256"])
    together = co_grouped_pairs(rep, matrix, stories)
    apart = separated_pairs(rep, candidates)
    frozen.mkdir()
    (frozen / "groups.json").write_text(json.dumps(groups), encoding="utf-8")
    for key in ("i", "j", "sim"):
        save_array(frozen / f"candidate_{key}.npy", candidates[key])
    for key, array in together.items():
        save_array(frozen / f"cogrouped_{key}.npy", array)
    manifest = {
        "rule": name, "selection": selection, "inputs": inputs, "groups_sha256": groups_sha256(groups),
        "run_groups_sha256": scored["arms"][name]["groups_sha256"],
        "candidate_pairs": int(len(candidates["i"])), "candidate_sha256": candidates["sha256"],
        "cogrouped_pairs": int(len(together["i"])), "cogrouped_sha256": cogrouped_sha256(together),
        "separated_pairs": int(len(apart["i"])), "separated_sha256": pairs_sha256(apart["i"], apart["j"], apart["sim"]),
        "files": {path.name: digest(path) for path in sorted(frozen.iterdir())},
        "result_sha256": digest(source / "result.json"), "selection_file_sha256": digest(source / "selection.json"),
        "startup": STARTUP,
    }
    save(frozen / "frozen.json", manifest)
    return manifest


def _loader(folder: Path) -> Callable[[str, tuple[str, ...]], dict]:
    def load(prefix: str, keys: tuple[str, ...]) -> dict:
        return {key: np.load(folder / f"{prefix}_{key}.npy", allow_pickle=False) for key in keys}
    return load


def frozen_populations(source: Path) -> dict:
    """The three populations Trial B needs, rebuilt from the frozen files after every hash is checked."""
    frozen = private_path(source) / "frozen"
    manifest = read_json(frozen / "frozen.json")
    for name, expected in manifest["files"].items():
        if digest(frozen / name) != expected:
            raise ValueError(f"a frozen file was changed: {name}")
    verified_selection(private_path(source))
    groups = json.loads((frozen / "groups.json").read_text(encoding="utf-8"))
    if groups_sha256(groups) != manifest["groups_sha256"] or manifest["rule"] != manifest["selection"]["selected"]:
        raise ValueError("the frozen assignments or rule differ from the saved selection")
    load = _loader(frozen)
    candidates, together = load("candidate", ("i", "j", "sim")), load("cogrouped", ("i", "j", "sim", "gap_us", "allowed"))
    position = {story: i for i, story in enumerate(dict.fromkeys(groups))}
    labels = np.array([position[group] for group in groups])
    apart = separated_pairs(labels, candidates)
    shared = labels[together["i"]] == labels[together["j"]]
    sizes = np.bincount(labels)
    if (pairs_sha256(candidates["i"], candidates["j"], candidates["sim"]) != manifest["candidate_sha256"]
            or cogrouped_sha256(together) != manifest["cogrouped_sha256"]
            or pairs_sha256(apart["i"], apart["j"], apart["sim"]) != manifest["separated_sha256"]
            or len(apart["i"]) != manifest["separated_pairs"] or not shared.all()
            or int((sizes * (sizes - 1) // 2).sum()) != manifest["cogrouped_pairs"]):
        raise ValueError("the frozen populations are not consistent with the frozen assignments")
    return {"groups": groups, "candidate": candidates, "cogrouped": together, "separated": apart,
            "manifest": manifest}


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawTextHelpFormatter)
    parser.add_argument("command", choices=("trial", "run", "freeze", "check-frozen"))
    parser.add_argument("step", nargs="?", choices=STEPS)
    parser.add_argument("--snapshot", type=Path, default=SNAPSHOT)
    parser.add_argument("--output", type=Path)
    parser.add_argument("--source", type=Path)
    parser.add_argument("--repeat", type=int, default=1)
    args = parser.parse_args()
    require_no_env_file()
    if args.snapshot.resolve() != SNAPSHOT.resolve():
        parser.error("Trial A runs on the fixed fresh snapshot only")
    with offline(), threadpool_limits(limits=THREADS):
        if args.command == "run":
            if args.step is None or args.output is None:
                parser.error("run needs a step and --output")
            run_step(args.snapshot, args.output, args.step, args.repeat)
        elif args.command == "trial":
            if args.output is None:
                parser.error("trial needs --output")
            result = trial(args.snapshot, args.output)
            print(json.dumps({"selected": result["selection"]["selected"], "outcome": result["selection"]["outcome"]}))
        elif args.source is None:
            parser.error(f"{args.command} needs --source")
        elif args.command == "freeze":
            manifest = freeze(args.source, args.snapshot)
            print(json.dumps({key: manifest[key] for key in ("rule", "candidate_pairs", "cogrouped_pairs", "separated_pairs")}))
        else:
            populations = frozen_populations(args.source)
            print(json.dumps({"frozen_ok": True, "rule": populations["manifest"]["rule"]}))


if __name__ == "__main__":
    main()
