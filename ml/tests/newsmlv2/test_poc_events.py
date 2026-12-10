"""POC.5 Trial A tests use made-up stories and vectors only; never the real corpus or database."""

from __future__ import annotations

import hashlib
import importlib.util
import json
import random
import shutil
import socket
import subprocess
from datetime import UTC, datetime, timedelta
from pathlib import Path

import numpy as np
import pytest
from scipy import sparse
from scipy.cluster.hierarchy import fcluster, linkage as scipy_linkage
from scipy.spatial.distance import squareform

import newsrec.model
from newsmlv2.dedup import is_recurring_template
from newsrec.data import read_json, write_json
from newsrec.model import story_groups

spec = importlib.util.spec_from_file_location("poc5_events", Path(__file__).parents[2] / "poc/poc5_events.py")
assert spec is not None and spec.loader is not None
poc5 = importlib.util.module_from_spec(spec)
spec.loader.exec_module(poc5)
REAL_ENSURE_CLEAN = poc5.ensure_clean
spec_verify = importlib.util.spec_from_file_location("poc5_verify", Path(__file__).parents[2] / "poc/poc5_verify.py")
assert spec_verify is not None and spec_verify.loader is not None
verify = importlib.util.module_from_spec(spec_verify)
spec_verify.loader.exec_module(verify)
spec_loader = importlib.util.spec_from_file_location("poc5_frozen", Path(__file__).parents[2] / "poc/poc5_frozen.py")
assert spec_loader is not None and spec_loader.loader is not None
loader = importlib.util.module_from_spec(spec_loader)
spec_loader.loader.exec_module(loader)
BASE = datetime(2026, 12, 1, tzinfo=UTC)
MICRO = timedelta(microseconds=1)


@pytest.fixture
def private(tmp_path, monkeypatch):
    monkeypatch.setenv("NEWS_ENV_FILE", "/nonexistent/x.env")
    monkeypatch.setattr(poc5, "OUTPUT_ROOT", tmp_path / "outputs")
    monkeypatch.setitem(poc5.STARTUP, "commit", "abcdef0123456789")
    monkeypatch.setitem(poc5.STARTUP, "code_changed_since_commit", False)
    monkeypatch.setattr(poc5, "ensure_clean", lambda: None)
    return tmp_path / "outputs/abcdef0"


def rows_for(publishers, offsets=None, *, verified=None, published=None):
    offsets = offsets or [timedelta(0)] * len(publishers)
    rows = []
    for n, publisher in enumerate(publishers):
        stamp = published[n] if published and n in published else (BASE + offsets[n]).isoformat()
        rows.append({"id": f"s{n:03}", "title": "alpha beta gamma delta", "text": "alpha", "publisher": publisher,
                     "published_at": stamp, "date_verified": True if verified is None else verified[n],
                     "normalized_url": f"u{n}", "content_hash": f"h{n}"})
    return rows


def build(rows, vectors):
    matrix = sparse.csr_matrix(np.asarray(vectors, dtype=np.float32))
    return matrix, poc5.build_stories(rows, matrix)


def scan(rows, vectors, **options):
    matrix, stories = build(rows, vectors)
    return matrix, stories, poc5.scan_pairs(rows, matrix, stories, **options)


def plane(angle, offset=0, width=2):
    vector = np.zeros(width, dtype=np.float32)
    vector[offset], vector[offset + 1] = np.cos(np.radians(angle)), np.sin(np.radians(angle))
    return vector


def pair_set(found):
    return set(zip(found["i"].tolist(), found["j"].tolist(), strict=True))


# --- candidate pairs ----------------------------------------------------------------------------------

def test_candidate_pairs_are_unique_sorted_batch_independent_and_stage_counts_add_up():
    rng = np.random.default_rng(4)
    count = 70
    vectors = np.abs(rng.normal(size=(count, 4))) + np.array([3.0, 0, 0, 0])
    vectors /= np.linalg.norm(vectors, axis=1, keepdims=True)
    vectors[[5, 9, 40]] = 0
    publishers = [f"P{k}" for k in rng.integers(0, 3, count)]
    offsets = [timedelta(hours=float(h)) for h in rng.integers(0, 130, count)]
    rows = rows_for(publishers, offsets, verified=[n % 11 != 3 for n in range(count)])
    matrix, stories, found = scan(rows, vectors)
    other = poc5.scan_pairs(rows, matrix, stories, batch=7)
    assert all(np.array_equal(found[key], other[key]) for key in ("i", "j", "sim")) and found["counts"] == other["counts"]
    i, j = found["i"], found["j"]
    assert (i < j).all() and len(pair_set(found)) == len(i)
    assert (np.lexsort((j, i)) == np.arange(len(i))).all()
    counts = found["counts"]
    assert counts["raw_pairs"] == sum(counts[key] for key in
                                      ("dropped_ineligible", "dropped_outside_window", "dropped_by_guard", "candidate_pairs"))
    assert all(value > 0 for value in counts.values())
    gram = (matrix @ matrix.T).toarray()
    expected = {(a, b) for a in range(count) for b in range(a + 1, count)
                if stories.eligible[a] and stories.eligible[b] and float(gram[a, b]) >= 0.5
                and abs(int(stories.times[a]) - int(stories.times[b])) <= poc5.WINDOW_US
                and not is_recurring_template(stories.docs[a], stories.docs[b])}
    assert pair_set(found) == expected


def test_window_and_guard_edges_match_production_on_exact_boundaries():
    offsets = [timedelta(0), timedelta(hours=48), timedelta(hours=48) + MICRO, timedelta(hours=20),
               timedelta(hours=20) + MICRO, timedelta(hours=30)]
    rows = rows_for(["P1", "P2", "P2", "P1", "P1", "P3"], offsets)
    _, stories, found = scan(rows, np.ones((6, 1)))
    pairs = pair_set(found)
    assert (0, 1) in pairs  # exactly 48 h counts
    assert (0, 2) not in pairs  # one microsecond more does not
    assert (0, 3) in pairs  # the same publisher at exactly 20 h is not blocked
    assert (0, 4) not in pairs  # more than 20 h apart from the same publisher is blocked
    assert (0, 5) in pairs  # another publisher at 30 h
    expected = {(a, b) for a in range(6) for b in range(a + 1, 6)
                if abs(int(stories.times[a]) - int(stories.times[b])) <= poc5.WINDOW_US
                and not is_recurring_template(stories.docs[a], stories.docs[b])}
    assert pairs == expected
    assert found["counts"]["dropped_outside_window"] >= 1 and found["counts"]["dropped_by_guard"] >= 1


def test_vector_pair_test_matches_the_scalar_guard_on_boundary_rich_sets():
    rng = random.Random(3)
    offsets = [timedelta(hours=rng.choice([0, 20, 40, 48, 68, 96])) + rng.choice([-MICRO, timedelta(0), MICRO])
               for _ in range(60)]
    rows = rows_for([rng.choice(["P1", "P2"]) for _ in range(60)], offsets)
    stories = poc5.build_stories(rows, sparse.csr_matrix(np.ones((60, 1), dtype=np.float32)))
    left, right = np.triu_indices(60, k=1)
    vector = poc5.forbidden_mask(stories, left, right)
    scalar = np.array([abs(int(stories.times[a]) - int(stories.times[b])) > poc5.WINDOW_US
                       or is_recurring_template(stories.docs[a], stories.docs[b])
                       for a, b in zip(left.tolist(), right.tolist(), strict=True)])
    gap = np.abs(stories.times[left] - stories.times[right])
    assert ((gap == poc5.GUARD_US) & (stories.publisher[left] == stories.publisher[right])).any()
    assert (gap == poc5.WINDOW_US).any() and vector.any() and (~vector).any()
    assert (vector == scalar).all()


def test_unverified_missing_naive_and_featureless_stories_are_excluded_and_counted():
    published = {2: None, 3: "2026-12-01T00:00:00", 4: "not a date"}
    rows = rows_for(["P", "P", "P", "Q", "R", "P", "P", "P"],
                    verified=[True, False, True, True, True, True, False, True], published=published)
    vectors = np.ones((8, 1))
    vectors[[5, 6]] = 0
    matrix, stories, found = scan(rows, vectors)
    assert stories.eligible.tolist() == [True, False, False, False, False, False, False, True]
    assert poc5.exclusion_counts(stories) == {"featureless_only": 1, "unverified_date_only": 4, "both": 1, "total": 6}
    assert pair_set(found) == {(0, 7)}
    assert found["counts"]["raw_pairs"] == 15 and found["counts"]["dropped_ineligible"] == 14


def test_cut_equality_counts_as_alike_for_the_candidate_floor():
    half = np.float32(0.5)
    for second, kept in ((half, True), (np.nextafter(half, np.float32(0)), False)):
        matrix = sparse.csr_matrix(np.array([[1.0, 0.0], [second, 0.8]], dtype=np.float32))
        rows = rows_for(["P", "P"])
        found = poc5.scan_pairs(rows, matrix, poc5.build_stories(rows, matrix))
        assert (len(found["i"]) == 1) is kept


AT_THE_CUT = ((np.float32(0.5), 0.5, True), (np.nextafter(np.float32(0.5), np.float32(0)), 0.5, False),
              (np.float32(0.6), 0.6, True), (np.nextafter(np.float32(0.6), np.float32(0)), 0.6, False))


def pair_at(second):
    """One candidate pair whose cosine is `second`; a floor of 0.4 keeps it a candidate whatever the cut."""
    matrix = sparse.csr_matrix(np.array([[1.0, 0.0], [second, 0.8]], dtype=np.float32))
    rows = rows_for(["P", "P"])
    stories = poc5.build_stories(rows, matrix)
    found = poc5.scan_pairs(rows, matrix, stories, floor=0.4)
    assert len(found["i"]) == 1
    return matrix, stories, found


def test_average_linkage_joins_a_pair_exactly_at_the_cut_and_not_the_next_float_below_it():
    for second, cut, together in AT_THE_CUT:
        matrix, stories, found = pair_at(second)
        linked = poc5.average_linkage(matrix, stories, found["i"], found["j"], found["sim"], cut)["rep"]
        assert bool(linked[0] == linked[1]) is together


def test_dbscan_joins_a_pair_exactly_at_the_cut_and_not_the_next_float_below_it():
    for second, cut, together in AT_THE_CUT:
        _, _, found = pair_at(second)
        density = poc5.dbscan_groups(2, found["i"], found["j"], found["sim"], cut, min_samples=2)["rep"]
        assert bool(density[0] == density[1]) is together


def test_edge_counts_at_the_cuts_count_a_pair_exactly_at_the_cut():
    for second, cut, together in AT_THE_CUT:
        _, _, found = pair_at(second)
        assert poc5.edges_at_cut(found["sim"])[f"{cut:.1f}"] == int(together)


def test_scan_counts_todays_funnel_with_the_production_comparison():
    cut = np.float32(poc5.TODAY_CUT)
    cases = {  # score, publishers, offsets, titles -> expected funnel entry
        "exactly the cut": (cut, ["P", "Q"], [0, 0], ["a b c d", "a b c d"], "passing"),
        "just below": (np.nextafter(cut, np.float32(0)), ["P", "Q"], [0, 0], ["a b c d", "a b c d"], None),
        "guard": (np.float32(1.0), ["P", "P"], [0, 30], ["a b c d", "a b c d"], "blocked_by_guard"),
        "title words": (np.float32(1.0), ["P", "Q"], [0, 0], ["a b c d", "e f g h"], "blocked_by_title_words"),
    }
    for name, (score, publishers, hours, titles, expected) in cases.items():
        rows = rows_for(publishers, [timedelta(hours=h) for h in hours])
        for row, title in zip(rows, titles, strict=True):
            row["title"] = title
        matrix = sparse.csr_matrix(np.array([[1.0, 0.0], [score, 0.1]], dtype=np.float32))
        funnel = poc5.scan_pairs(rows, matrix, poc5.build_stories(rows, matrix))["today"]
        assert funnel["pairs_at_or_above_cut"] == (expected is not None), name
        if expected:
            assert funnel[expected] == 1, name
        merged = story_groups(rows, matrix)
        assert (merged[0] == merged[1]) is (expected == "passing"), name


# --- average linkage ----------------------------------------------------------------------------------

def test_average_linkage_splits_a_chain_that_single_link_would_join():
    vectors = np.array([plane(angle) for angle in (0, 22, 44, 66, 88)])
    rows = rows_for(["P"] * 5)
    matrix, stories, found = scan(rows, vectors)
    assert pair_set(found) == {(a, b) for a in range(5) for b in range(a + 1, 5) if b - a <= 2}
    linked = poc5.average_linkage(matrix, stories, found["i"], found["j"], found["sim"], 0.7)["rep"]
    assert linked.tolist() == [0, 0, 2, 2, 2]
    gram = (matrix @ matrix.T).toarray().astype(np.float64)
    single = fcluster(scipy_linkage(squareform(1 - gram, checks=False), method="single"), t=0.3, criterion="distance")
    assert len(set(single.tolist())) == 1 and len(set(linked.tolist())) == 2
    oracle = fcluster(scipy_linkage(squareform(np.maximum(0, 1 - gram), checks=False), method="average"),
                      t=1.0 - 0.7, criterion="distance")
    assert poc5.canonical(oracle).tolist() == linked.tolist()


def test_equal_merge_distances_follow_scipy_order_with_stories_in_snapshot_order():
    rows = rows_for(["P"] * 3)
    for vectors in ([[1, 0], [0.7, 0.7], [0, 1]], [[0, 1], [0.7, 0.7], [1, 0]]):
        matrix, stories, found = scan(rows, vectors)
        assert pair_set(found) == {(0, 1), (1, 2)}  # two equal pairs; the third pair is far apart
        assert poc5.average_linkage(matrix, stories, found["i"], found["j"], found["sim"], 0.5)["rep"].tolist() == [0, 0, 2]


def test_forbidden_pairs_never_share_a_linkage_group_but_dbscan_can_chain_past_them():
    offsets = [timedelta(0), timedelta(hours=10), timedelta(hours=30), timedelta(hours=15)]
    rows = rows_for(["P1", "P2", "P1", "P3"], offsets)
    vectors = np.array([[1.0, 0.02], [1.0, 0.04], [1.0, 0.06], [1.0, 0.08]])
    vectors /= np.linalg.norm(vectors, axis=1, keepdims=True)
    matrix, stories, found = scan(rows, vectors)
    assert (0, 2) not in pair_set(found)
    linked = poc5.average_linkage(matrix, stories, found["i"], found["j"], found["sim"], 0.5)["rep"]
    assert linked[0] != linked[2] and poc5.forbidden_report(linked, stories)["forbidden_pairs"] == 0
    chained = poc5.dbscan_groups(4, found["i"], found["j"], found["sim"], 0.5)["rep"]
    assert chained.tolist() == [0, 0, 0, 0]
    report = poc5.forbidden_report(chained, stories)
    assert (report["forbidden_pairs"], report["groups_with_forbidden_pair"], report["pairs_judged"]) == (1, 1, 6)


def test_a_piece_above_the_bound_is_refused_not_approximated():
    vectors = np.array([plane(angle) for angle in (0, 22, 44, 66, 88)])
    rows = rows_for(["P"] * 5)
    matrix, stories, found = scan(rows, vectors)
    pairs = {key: found[key] for key in ("i", "j", "sim")}
    refused = poc5.run_arm("linkage-0.7", matrix, stories, pairs, max_piece=4)
    assert refused["status"] == "refused" and "rep" not in refused
    assert (refused["details"]["largest_piece"], refused["details"]["bound"]) == (5, 4)
    assert poc5.run_arm("linkage-0.7", matrix, stories, pairs, max_piece=5)["status"] == "ok"


def test_audit_catches_a_vector_test_that_differs_from_the_guard(monkeypatch):
    offsets = [timedelta(0), timedelta(hours=1), timedelta(hours=30)]
    rows = rows_for(["P", "Q", "P"], offsets)
    matrix, stories, found = scan(rows, np.ones((3, 1)))
    monkeypatch.setattr(poc5, "forbidden_mask", lambda *_args: np.zeros(1, dtype=bool))
    with pytest.raises(RuntimeError, match="vector pair test"):
        poc5.average_linkage(matrix, stories, found["i"], found["j"], found["sim"], 0.5)


def test_piece_distances_forbid_exactly_the_pairs_production_forbids_in_every_block():
    rng = random.Random(8)
    count = 30
    offsets = [timedelta(hours=rng.choice([0, 20, 40, 48, 68, 96])) + rng.choice([-MICRO, timedelta(0), MICRO])
               for _ in range(count)]
    rows = rows_for([rng.choice(["P1", "P2"]) for _ in range(count)], offsets)
    vectors = np.abs(np.random.default_rng(8).normal(size=(count, 3))) + 0.1
    vectors /= np.linalg.norm(vectors, axis=1, keepdims=True)
    matrix, stories = build(rows, vectors)
    members = np.array([n for n in range(count) if n % 7 != 3])  # a piece is a subset of the stories
    gram = (matrix @ matrix.T).toarray().astype(np.float64)
    pairs = [(int(members[a]), int(members[b])) for a in range(len(members)) for b in range(a + 1, len(members))]
    forbidden = np.array([abs(int(stories.times[i]) - int(stories.times[j])) > poc5.WINDOW_US
                          or is_recurring_template(stories.docs[i], stories.docs[j]) for i, j in pairs])
    gap = np.array([abs(int(stories.times[i]) - int(stories.times[j])) for i, j in pairs])
    same = np.array([stories.publisher[i] == stories.publisher[j] for i, j in pairs])
    assert ((gap == poc5.GUARD_US) & same).any() and ((gap == poc5.GUARD_US + 1) & same).any()
    assert (gap == poc5.WINDOW_US).any() and (gap == poc5.WINDOW_US + 1).any() and forbidden.any() and (~forbidden).any()
    expected = np.array([max(0.0, 1.0 - gram[i, j]) for i, j in pairs])
    for block in (1, 2, 7, 256):  # a block smaller than the piece must give the same distances
        got = poc5.piece_distances(members, matrix, stories, block=block)
        assert ((got == poc5.FORBIDDEN_DISTANCE) == forbidden).all()
        assert np.allclose(got[~forbidden], expected[~forbidden], atol=1e-6)


def test_piecewise_average_linkage_equals_whole_matrix_average_linkage_with_forbidden_pairs():
    rng = np.random.default_rng(23)
    count = 60
    vectors = rng.normal(size=(8, 10))[rng.integers(0, 8, count)] + 0.6 * rng.normal(size=(count, 10))
    vectors /= np.linalg.norm(vectors, axis=1, keepdims=True)
    offsets = [timedelta(hours=float(h)) for h in rng.integers(0, 90, count)]
    publishers = [f"P{k}" for k in rng.integers(0, 3, count)]
    twins = np.array([[1.0, 0.2, 0, 0], [1.0, 0.3, 0, 0], [0, 0, 1.0, 0.4], [0, 0, 0.8, 1.0]])  # two pieces of two
    twins /= np.linalg.norm(twins, axis=1, keepdims=True)
    vectors = np.vstack([np.hstack([vectors, np.zeros((count, 4))]), np.hstack([np.zeros((4, 10)), twins])])
    rows = rows_for([*publishers, "A1", "A2", "B1", "B2"], [*offsets, *(timedelta(hours=h) for h in (10, 12, 30, 31))])
    count += 4
    matrix, stories, found = scan(rows, vectors)
    gram = (matrix @ matrix.T).toarray().astype(np.float64)
    forbidden = np.array([[a != b and (abs(int(stories.times[a]) - int(stories.times[b])) > poc5.WINDOW_US
                                       or is_recurring_template(stories.docs[a], stories.docs[b]))
                           for b in range(count)] for a in range(count)])
    plain = np.maximum(0.0, 1.0 - gram)
    np.fill_diagonal(plain, 0.0)

    def whole(distances, cut):
        merged = fcluster(scipy_linkage(squareform(distances, checks=False), method="average"),
                          t=1.0 - cut, criterion="distance")
        return poc5.canonical(merged).tolist()

    forbidden_matters = False
    for cut in (0.5, 0.6, 0.7):
        result = poc5.average_linkage(matrix, stories, found["i"], found["j"], found["sim"], cut)
        want = whole(np.where(forbidden, poc5.FORBIDDEN_DISTANCE, plain), cut)
        assert result["details"]["pieces"] >= 2 and result["rep"].tolist() == want
        forbidden_matters |= whole(plain, cut) != want
    assert forbidden_matters  # without the forbidden pairs the groups would be different


# --- DBSCAN -----------------------------------------------------------------------------------------

def reference_dbscan(n, edges, min_samples):
    near = [{i} for i in range(n)]
    for a, b in edges:
        near[a].add(b)
        near[b].add(a)
    core = [len(near[i]) >= min_samples for i in range(n)]
    label = [-1] * n
    clusters = 0
    for start in range(n):
        if label[start] != -1 or not core[start]:
            continue
        label[start] = clusters
        stack = [start]
        while stack:
            at = stack.pop()
            for other in near[at]:
                if label[other] == -1:
                    label[other] = clusters
                    if core[other]:
                        stack.append(other)
        clusters += 1
    return [n + i if label[i] == -1 else label[i] for i in range(n)]


def dbscan_on(n, edges, sims=None, min_samples=poc5.MIN_SAMPLES, cut=0.5):
    sims = np.full(len(edges), 0.9, dtype=np.float32) if sims is None else np.asarray(sims, dtype=np.float32)
    return poc5.dbscan_groups(n, np.array([a for a, _ in edges], dtype=np.int32),
                              np.array([b for _, b in edges], dtype=np.int32), sims, cut,
                              min_samples=min_samples)["rep"].tolist()


def test_dbscan_keeps_zero_distance_neighbours_and_clips_rounding_above_one():
    edges = [(0, 1), (0, 2), (1, 2)]
    assert dbscan_on(3, edges, [1.0, 1.0, 1.0]) == [0, 0, 0]  # identical stories: distance exactly 0
    assert dbscan_on(3, edges, [1.0000001, 1.0, 1.0000001]) == [0, 0, 0]  # a score above 1 is clipped, not negative


def test_dbscan_noise_stays_alone_and_a_story_counts_itself():
    edges = [(0, 1), (0, 2), (1, 2), (3, 4)]
    assert dbscan_on(7, edges) == [0, 0, 0, 3, 4, 5, 6]  # the lone pair has too few neighbours: noise, one by one
    assert dbscan_on(7, edges, min_samples=2) == [0, 0, 0, 3, 3, 5, 6]


def test_dbscan_matches_a_reference_and_a_border_story_joins_the_first_cluster_in_snapshot_order():
    rng = random.Random(11)
    for _ in range(40):
        n = rng.randint(4, 16)
        edges = sorted({tuple(sorted(pair)) for pair in
                        ((rng.randrange(n), rng.randrange(n)) for _ in range(rng.randint(0, 3 * n))) if pair[0] != pair[1]})
        for min_samples in (2, 3, 4):
            sims = [rng.uniform(0.5, 1.0) for _ in edges]
            want = poc5.canonical(np.array(reference_dbscan(n, edges, min_samples))).tolist()
            assert dbscan_on(n, edges, sims, min_samples) == want
    # With min_samples 4 a border story can touch two clusters (with 3 it has one neighbour, so it cannot).
    block = [(a, b) for a in range(4) for b in range(a + 1, 4)]
    later = [(a + 5, b + 5) for a, b in block]
    strong = np.full(len(block) * 2, 0.9)
    for second in ((4, 5), (4, 8)):
        # The border story is nearer the second cluster (0.95 against 0.6), and still joins the first.
        assert dbscan_on(9, [*block, *later, (3, 4), second], [*strong, 0.6, 0.95],
                         min_samples=4) == [0, 0, 0, 0, 0, 5, 5, 5, 5]


def test_rules_without_any_pair_leave_every_story_alone():
    empty = np.empty(0, dtype=np.int32)
    assert poc5.dbscan_groups(4, empty, empty, np.empty(0, dtype=np.float32), 0.5)["rep"].tolist() == [0, 1, 2, 3]
    rows = rows_for(["P"] * 4)
    matrix, stories = build(rows, np.eye(4))
    pairs = {"i": empty, "j": empty, "sim": np.empty(0, dtype=np.float32)}
    for arm in poc5.ARMS:
        assert poc5.run_arm(arm, matrix, stories, pairs)["rep"].tolist() == [0, 1, 2, 3]


def test_arms_use_three_as_min_samples_and_dispatch_by_name():
    rows = rows_for(["P", "Q"])
    matrix, stories, found = scan(rows, [[1.0, 0.0], [0.9, 0.3]])
    pairs = {key: found[key] for key in ("i", "j", "sim")}
    assert poc5.run_arm("dbscan-0.5", matrix, stories, pairs)["rep"].tolist() == [0, 1]
    assert poc5.run_arm("linkage-0.5", matrix, stories, pairs)["rep"].tolist() == [0, 0]


# --- what each rule records -----------------------------------------------------------------------------

def stories_with(publishers):
    rows = rows_for(publishers)
    return poc5.build_stories(rows, sparse.csr_matrix(np.ones((len(rows), 1), dtype=np.float32)))


def test_distinct_publishers_not_article_count():
    stories = stories_with(["A", "A", "B", "C", "C", "D", "E", "F", "F", "A"])
    rep = np.array([0, 0, 0, 3, 3, 3, 3, 7, 7, 9])
    metrics = poc5.group_metrics(rep, stories)
    assert metrics["groups_with_3_publishers"] == 1  # three stories from two publishers do not count


def test_group_metrics_report_groups_grouped_stories_largest_group_and_size_table():
    stories = stories_with(["A"] * 40)
    rep = np.array([0] * 3 + [3] * 4 + [7] * 2 + [9] * 31)
    metrics = poc5.group_metrics(rep, stories)
    assert (metrics["groups"], metrics["grouped_stories"], metrics["largest_group"]) == (4, 40, 31)
    assert metrics["size_table"] == {"2": 1, "3": 1, "4": 1, "5": 0, "6-10": 0, "11-30": 0, "31+": 1}
    alone = poc5.group_metrics(np.arange(5), stories_with(["A"] * 5))
    assert (alone["groups"], alone["grouped_stories"], alone["largest_group"]) == (5, 0, 1)


def test_kept_from_today_counts_pairs_stories_and_whole_groups():
    today = np.array([0, 0, 2, 2, 2, 5, 6, 7])
    rule = np.array([0, 0, 0, 3, 3, 5, 5, 7])
    assert poc5.kept_together(today, rule) == {
        "today_pairs": 4, "pairs_kept_together": 2, "today_grouped_stories": 5, "stories_still_grouped": 5,
        "today_groups": 2, "groups_kept_whole": 1}


def test_forbidden_report_counts_groups_and_pairs_and_skips_excluded_stories():
    offsets = [timedelta(0), timedelta(hours=10), timedelta(hours=30), timedelta(0), timedelta(hours=100),
               timedelta(0), timedelta(hours=60)]
    rows = rows_for(["P1", "P2", "P1", "P9", "P3", "P4", "P5"], offsets, verified=[True, True, True, False] + [True] * 3)
    stories = poc5.build_stories(rows, sparse.csr_matrix(np.ones((7, 1), dtype=np.float32)))
    report = poc5.forbidden_report(np.array([0, 0, 0, 0, 4, 5, 5]), stories)
    assert report == {"groups_with_forbidden_pair": 2, "forbidden_pairs": 2, "pairs_judged": 4,
                      "pairs_with_excluded_story": 3}


def test_group_lists_keep_membership_when_ids_are_normalized():
    stories = stories_with(["P"] * 6)
    rep = poc5.rep_from_ids(stories, ["s001", "s001", "s003", "s003", "s001", "s005"])
    assert rep.tolist() == [0, 0, 2, 2, 0, 5]
    assert poc5.ids_for(stories, rep) == ["s000", "s000", "s002", "s002", "s000", "s005"]
    with pytest.raises(ValueError, match="unknown"):
        poc5.rep_from_ids(stories, ["s001"] * 5 + ["nobody"])
    with pytest.raises(ValueError, match="one entry"):
        poc5.rep_from_ids(stories, ["s001"])


def entry(largest, *, status="ok", identical=True, ratio=5.0):
    return {"status": status, "identical_runs": identical, "largest_group": largest, "ratio_to_today": ratio}


def test_selection_takes_the_loosest_eligible_cut_linkage_first_and_has_no_fallback():
    everything = {name: entry(10) for name in poc5.ARMS}
    assert poc5.select_rule(everything)["selected"] == "linkage-0.5"
    assert poc5.select_rule({**everything, "linkage-0.5": entry(31), "dbscan-0.5": entry(30)})["selected"] == "dbscan-0.5"
    mixed = {"linkage-0.5": entry(None, status="refused"), "dbscan-0.5": entry(4, identical=False),
             "linkage-0.6": entry(40), "dbscan-0.6": entry(31), "linkage-0.7": entry(5), "dbscan-0.7": entry(1)}
    chosen = poc5.select_rule(mixed)
    assert chosen["selected"] == "linkage-0.7"
    assert [row["eligible"] for row in chosen["table"]] == [False, False, False, False, True, True]
    assert chosen["table"][0]["reasons"] == ["not run"] and "different groups" in chosen["table"][1]["reasons"][0]
    none = poc5.select_rule({name: entry(31) for name in poc5.ARMS})
    assert (none["selected"], none["outcome"]) == (None, "not met")
    assert poc5.select_rule({"linkage-0.5": entry(3, ratio=0.2)})["selected"] == "linkage-0.5"  # the ratio is only reported
    assert poc5.select_rule({})["selected"] is None


# --- Trial B populations ------------------------------------------------------------------------------

def test_frozen_populations_hold_pairs_below_the_cut_and_the_compared_but_separated_pairs():
    vectors = np.array([plane(a, 0, 4) for a in (0, 31.8, 63.6)] + [plane(a, 2, 4) for a in (0, 20, 70, 90)])
    rows = rows_for(["P"] * 7)
    matrix, stories, found = scan(rows, vectors)
    rep = poc5.average_linkage(matrix, stories, found["i"], found["j"], found["sim"], 0.6)["rep"]
    assert rep.tolist() == [0, 0, 0, 3, 3, 5, 5]
    together = poc5.co_grouped_pairs(rep, matrix, stories)
    pairs = list(zip(together["i"].tolist(), together["j"].tolist(), strict=True))
    assert pairs == [(0, 1), (0, 2), (1, 2), (3, 4), (5, 6)]
    assert together["sim"][1] < 0.5 and together["allowed"].all()  # a pair below even the loosest cut
    apart = poc5.separated_pairs(rep, {key: found[key] for key in ("i", "j", "sim")})
    assert list(zip(apart["i"].tolist(), apart["j"].tolist(), strict=True)) == [(4, 5)]
    assert apart["sim"][0] > 0.6  # compared, above the cut, and still kept apart


# --- the whole trial ---------------------------------------------------------------------------------

def made_up_snapshot(save_documents, root, count=160):
    rng = random.Random(7)
    vocabulary = [f"w{n}" for n in range(600)]
    events = [rng.sample(vocabulary, 24) for _ in range(30)]
    rows = []
    for _ in range(count):
        event = rng.randrange(len(events))
        words = [word for word in events[event] if rng.random() < 0.85] + rng.sample(vocabulary, 3)
        rows.append({"title": " ".join(words[:6]), "text": " ".join(words), "publisher": f"P{rng.randrange(8)}",
                     "published": BASE + timedelta(hours=event * 6 + rng.randint(0, 40))})
    rows += [{**rows[n], "publisher": "Copy", "published": rows[n]["published"] + timedelta(hours=1)}
             for n in range(0, 20, 2)]
    rows = [{"id": f"a{n:04}", "title": row["title"], "text": row["text"], "publisher": row["publisher"],
             "published_at": row["published"].isoformat(), "date_verified": n % 29 != 0,
             "normalized_url": f"u{n}", "content_hash": f"h{n}"} for n, row in enumerate(rows)]
    snapshot = root / "made-up"
    save_documents(snapshot, rows)
    write_json(snapshot / "groups.json", story_groups(rows, poc5.harness.grouping_matrix(rows)))
    return snapshot, rows


def inline(snapshot, output, step, repeat):
    poc5.run_step(snapshot, output, step, repeat, expected_sha256=None)


@pytest.fixture
def trial_run(tmp_path, private, save_documents):
    snapshot, rows = made_up_snapshot(save_documents, tmp_path)
    result = poc5.trial(snapshot, private / "trial", spawn=inline, expected_sha256=None)
    return snapshot, private / "trial", result, rows


def test_trial_scores_every_rule_saves_the_selection_and_freezes_the_populations(trial_run):
    snapshot, out, result, rows = trial_run
    rules = {**result["arms"], "today": result["today"]}
    assert result["selection"]["selected"] is not None and set(result["arms"]) == set(poc5.ARMS)
    assert all(entry["identical_runs"] and entry["status"] == "ok" for entry in rules.values())
    assert result["today"]["reproduces_saved_groups"] and result["today"]["grouped_stories"] > 0
    assert read_json(out / "selection.json") == result["selection"]
    assert result["selection_file_sha256"] == poc5.digest(out / "selection.json")
    # A direct calculation with the same functions gives the same groups and counts.
    light = poc5.read_rows(snapshot, fields=poc5.ROW_FIELDS)
    matrix = poc5.load_matrix(out, result["inputs"])
    stories = poc5.build_stories(light, matrix)
    found = poc5.scan_pairs(light, matrix, stories)
    assert result["pairs"]["counts"] == found["counts"]
    assert result["pairs"]["candidate_sha256"] == poc5.pairs_sha256(found["i"], found["j"], found["sim"])
    direct = poc5.average_linkage(matrix, stories, found["i"], found["j"], found["sim"], 0.5)
    assert result["arms"]["linkage-0.5"]["groups_sha256"] == poc5.groups_sha256(poc5.ids_for(stories, direct["rep"]))
    assert result["arms"]["linkage-0.5"]["ratio_to_today"] == pytest.approx(
        result["arms"]["linkage-0.5"]["grouped_stories"] / result["today"]["grouped_stories"])
    manifest = poc5.freeze(out, snapshot, expected_sha256=None)
    populations = poc5.frozen_populations(out)
    sizes = np.bincount(poc5.rep_from_ids(stories, populations["groups"]))
    assert manifest["rule"] == result["selection"]["selected"]
    assert len(populations["cogrouped"]["i"]) == int((sizes * (sizes - 1) // 2).sum()) == manifest["cogrouped_pairs"]
    chosen = poc5.rep_from_ids(stories, populations["groups"])
    assert (populations["candidate"]["i"] < populations["candidate"]["j"]).all()
    pairs_of = {name: set(zip(part["i"].tolist(), part["j"].tolist(), strict=True))
                for name, part in (("candidate", populations["candidate"]), ("together", populations["cogrouped"]),
                                   ("apart", populations["separated"]))}
    assert pairs_of["apart"] <= pairs_of["candidate"] and not pairs_of["apart"] & pairs_of["together"]
    assert pairs_of["candidate"] - pairs_of["apart"] <= pairs_of["together"]  # a compared pair is apart or together
    assert ((chosen[populations["cogrouped"]["i"]] == chosen[populations["cogrouped"]["j"]]).all()
            and (chosen[populations["separated"]["i"]] != chosen[populations["separated"]["j"]]).all())


def test_today_arm_is_production_story_groups_and_must_reproduce_the_saved_groups(tmp_path, private, save_documents):
    snapshot, rows = made_up_snapshot(save_documents, tmp_path)
    out = private / "good"
    out.mkdir(parents=True)
    poc5.run_step(snapshot, out, "prepare", 1, expected_sha256=None)
    result = poc5.run_step(snapshot, out, "today", 1, expected_sha256=None)
    assert poc5.story_groups is newsrec.model.story_groups
    assert result["function"] == "newsrec.model.story_groups" and result["reproduces_saved_groups"]
    write_json(snapshot / "groups.json", ["x"] * len(rows))
    bad = private / "bad"
    bad.mkdir(parents=True)
    poc5.run_step(snapshot, bad, "prepare", 1, expected_sha256=None)
    with pytest.raises(RuntimeError, match="not proven"):
        poc5.run_step(snapshot, bad, "today", 1, expected_sha256=None)


def test_overwritten_evidence_and_second_runs_are_refused(trial_run, private):
    snapshot, out, result, _ = trial_run
    with pytest.raises(FileExistsError):
        poc5.trial(snapshot, out, spawn=inline, expected_sha256=None)
    with pytest.raises(FileExistsError):
        poc5.run_step(snapshot, out, "pairs", 1, expected_sha256=None)
    with pytest.raises(FileExistsError):
        poc5.save(out / "result.json", {})
    poc5.freeze(out, snapshot, expected_sha256=None)
    with pytest.raises(FileExistsError):
        poc5.freeze(out, snapshot, expected_sha256=None)


def test_modified_inputs_are_refused(tmp_path, private, save_documents):
    snapshot, rows = made_up_snapshot(save_documents, tmp_path)
    out = private / "trial"
    out.mkdir(parents=True)
    with pytest.raises(ValueError, match="pinned hash"):
        poc5.run_step(snapshot, out, "prepare", 1, expected_sha256="0" * 64)
    poc5.run_step(snapshot, out, "prepare", 1, expected_sha256=None)
    documents = (snapshot / "documents.jsonl").read_text()
    (snapshot / "documents.jsonl").write_text(documents + "\n")
    with pytest.raises(ValueError, match="documents differ"):
        poc5.run_step(snapshot, out, "pairs", 1, expected_sha256=None)
    (snapshot / "documents.jsonl").write_text(documents)
    saved = read_json(out / "inputs/inputs.json")
    shape = (saved["matrix"]["rows"], saved["matrix"]["columns"])
    (out / "inputs/matrix.npz").unlink()
    with (out / "inputs/matrix.npz").open("xb") as stream:
        sparse.save_npz(stream, sparse.csr_matrix(([1.0], ([0], [0])), shape=shape, dtype=np.float32), compressed=False)
    with pytest.raises(ValueError, match="matrix differs"):
        poc5.run_step(snapshot, out, "pairs", 1, expected_sha256=None)


def test_saved_candidate_pairs_must_match_their_recorded_hash(tmp_path, private, save_documents):
    snapshot, _ = made_up_snapshot(save_documents, tmp_path)
    out = private / "trial"
    out.mkdir(parents=True)
    for step in ("prepare", "pairs"):
        poc5.run_step(snapshot, out, step, 1, expected_sha256=None)
    poc5.load_pairs(out)
    pairs = out / "runs/pairs/r1/candidate_sim.npy"
    np.save(pairs, np.load(pairs) * np.float32(0.99))
    with pytest.raises(ValueError, match="recorded hash"):
        poc5.load_pairs(out)


def test_saved_selection_cannot_change(trial_run, private):
    snapshot, out, result, _ = trial_run
    assert poc5.verified_selection(out) == result["selection"]
    formatting = private / "formatting"
    shutil.copytree(out, formatting)  # the same content in other bytes still changes the saved file
    (formatting / "selection.json").write_text(json.dumps(result["selection"], indent=2))
    other_rule = private / "other-rule"
    shutil.copytree(out, other_rule)
    (other_rule / "selection.json").write_text(json.dumps({**result["selection"], "selected": "dbscan-0.7"}))
    for copy in (formatting, other_rule):
        for call in (lambda copy=copy: poc5.verified_selection(copy),
                     lambda copy=copy: poc5.freeze(copy, snapshot, expected_sha256=None)):
            with pytest.raises(ValueError, match="selection"):
                call()
    forged = private / "forged"
    shutil.copytree(out, forged)
    fake = {**result["selection"], "selected": "dbscan-0.7"}
    (forged / "selection.json").write_text(json.dumps(fake))
    document = read_json(forged / "result.json")
    document["selection"], document["selection_file_sha256"] = fake, poc5.digest(forged / "selection.json")
    (forged / "result.json").write_text(json.dumps(document))
    with pytest.raises(ValueError, match="fixed rule"):
        poc5.verified_selection(forged)


def test_nothing_is_frozen_when_no_rule_is_eligible(tmp_path, private, save_documents, monkeypatch):
    snapshot, _ = made_up_snapshot(save_documents, tmp_path)
    monkeypatch.setattr(poc5, "MAX_GROUP", 1)
    result = poc5.trial(snapshot, private / "strict", spawn=inline, expected_sha256=None)
    assert (result["selection"]["selected"], result["selection"]["outcome"]) == (None, "not met")
    with pytest.raises(RuntimeError, match="nothing is frozen"):
        poc5.freeze(private / "strict", snapshot, expected_sha256=None)
    assert not (private / "strict/frozen").exists()


def test_frozen_files_cannot_be_changed_or_overwritten(trial_run):
    snapshot, out, _, _ = trial_run
    poc5.freeze(out, snapshot, expected_sha256=None)
    assert poc5.frozen_populations(out)["manifest"]["rule"]
    target = out / "frozen/cogrouped_sim.npy"
    original = target.read_bytes()
    target.write_bytes(original[:-1] + bytes([original[-1] ^ 1]))
    with pytest.raises(ValueError, match="frozen file was changed"):
        poc5.frozen_populations(out)
    target.write_bytes(original)
    assert poc5.frozen_populations(out)["groups"]
    with pytest.raises(FileExistsError):
        poc5.save_array(out / "frozen/cogrouped_sim.npy", np.zeros(1))


def test_scoring_refuses_runs_from_other_code_or_with_changed_groups_or_a_changed_today_arm(trial_run):
    snapshot, out, _, _ = trial_run
    other = out / "runs/linkage-0.5/r2/result.json"
    saved = read_json(other)
    other.write_text(json.dumps({**saved, "startup": {**saved["startup"], "commit": "fedcba9"}}))
    with pytest.raises(RuntimeError, match="different code"):
        poc5.aggregate(out, snapshot, expected_sha256=None)
    other.write_text(json.dumps(saved))
    groups = out / "runs/dbscan-0.5/r3/groups.json"
    groups_text = groups.read_text()
    groups.write_text(json.dumps(["a0000"] * len(json.loads(groups_text))))
    with pytest.raises(RuntimeError, match="differs from its recorded hash"):
        poc5.aggregate(out, snapshot, expected_sha256=None)
    groups.write_text(groups_text)
    today = out / "runs/today/r1/result.json"
    record = read_json(today)
    today.write_text(json.dumps({**record, "function": "poc1_groups.story_groups_fast"}))
    with pytest.raises(RuntimeError, match="not production"):
        poc5.aggregate(out, snapshot, expected_sha256=None)
    today.write_text(json.dumps(record))
    assert poc5.aggregate(out, snapshot, expected_sha256=None)["selection"]["selected"]


def test_scoring_refuses_other_pairs_other_status_uncommitted_code_other_inputs_and_other_exclusions(trial_run, tmp_path):
    snapshot, out, _, _ = trial_run

    def refused(name, path, change, error, match):
        copy = tmp_path / name
        shutil.copytree(out, copy)
        record = read_json(copy / path)
        change(record)
        (copy / path).write_text(json.dumps(record))
        with pytest.raises(error, match=match):
            poc5.aggregate(copy, snapshot, expected_sha256=None)

    other = "0" * 64
    refused("pairs", "runs/pairs/r2/result.json", lambda record: record.update(candidate_sha256=other),
            RuntimeError, "candidate pairs differ between runs")
    refused("arm-pairs", "runs/linkage-0.5/r2/result.json", lambda record: record.update(candidate_sha256=other),
            RuntimeError, "used other candidate pairs")
    refused("status", "runs/linkage-0.5/r2/result.json", lambda record: record.update(status="refused"),
            RuntimeError, "runs differ in status")
    refused("uncommitted", "runs/dbscan-0.6/r3/result.json",
            lambda record: record["startup"].update(code_changed_since_commit=True), RuntimeError, "uncommitted code")
    refused("inputs", "runs/dbscan-0.6/r3/result.json", lambda record: record["inputs"].update(stories=1),
            RuntimeError, "different inputs")
    refused("exclusions", "inputs/inputs.json", lambda record: record["exclusions"].update(total=-1),
            ValueError, "exclusion counts differ")


def test_a_failing_child_stops_the_trial_and_its_log_needs_a_new_private_path(private, tmp_path, monkeypatch):
    calls = []

    def fake_run(command, **options):
        calls.append((command, options))
        return subprocess.CompletedProcess(command, 0 if len(calls) == 1 else 3, "", "boom")

    monkeypatch.setattr(subprocess, "run", fake_run)
    out = private / "trial"
    out.mkdir(parents=True)
    poc5.run_child(tmp_path / "snapshot", out, "pairs", 2)  # a child that exits cleanly leaves no log
    command, options = calls[0]
    assert command[2:4] == ["run", "pairs"] and command[-1] == "2" and options["env"]["NEWS_ENV_FILE"] == "/nonexistent/x.env"
    assert not list(out.glob("*.stderr.txt"))
    with pytest.raises(RuntimeError, match="child failed: pairs run 2; details in"):
        poc5.run_child(tmp_path / "snapshot", out, "pairs", 2)
    assert (out / "pairs-r2.stderr.txt").read_text() == "boom"
    with pytest.raises(RuntimeError, match="no log was written"):  # the log is never overwritten
        poc5.run_child(tmp_path / "snapshot", out, "pairs", 2)
    with pytest.raises(RuntimeError, match="no log was written"):  # and never goes outside the private folder
        poc5.run_child(tmp_path / "snapshot", tmp_path / "elsewhere", "pairs", 2)
    assert not (tmp_path / "elsewhere").exists()


# --- guards ------------------------------------------------------------------------------------------

def test_private_output_guards_escape_commit_symlink_and_overwrite(private, tmp_path):
    private.mkdir(parents=True)
    assert poc5.output_directory(private / "new") == private / "new"
    for path in (tmp_path / "outside", private.parent / "wrong/new", private):
        with pytest.raises((ValueError, FileExistsError)):
            poc5.output_directory(path)
    (private / "escape").symlink_to(tmp_path, target_is_directory=True)
    with pytest.raises(ValueError):
        poc5.output_directory(private / "escape/new")
    poc5.save(private / "once.json", {"safe": True})
    with pytest.raises(FileExistsError):
        poc5.save(private / "once.json", {})


def test_an_existing_env_file_setting_is_refused(monkeypatch):
    monkeypatch.setenv("NEWS_ENV_FILE", "/dev/null")
    with pytest.raises(RuntimeError, match="NEWS_ENV_FILE"):
        poc5.require_no_env_file()
    monkeypatch.delenv("NEWS_ENV_FILE")
    with pytest.raises(RuntimeError, match="NEWS_ENV_FILE"):
        poc5.require_no_env_file()


def test_offline_refuses_create_connection():
    with poc5.offline(), pytest.raises(RuntimeError, match="offline"):
        socket.create_connection(("127.0.0.1", 1))


def test_offline_refuses_a_plain_socket_connect():
    with poc5.offline(), socket.socket() as stream, pytest.raises(RuntimeError, match="offline"):
        stream.connect(("127.0.0.1", 1))


def test_offline_refuses_a_socket_connect_ex():
    with poc5.offline(), socket.socket() as stream, pytest.raises(RuntimeError, match="offline"):
        stream.connect_ex(("127.0.0.1", 1))


def test_clean_tree_guard_checks_startup_and_current_commit(monkeypatch):
    monkeypatch.setitem(poc5.STARTUP, "code_changed_since_commit", True)
    with pytest.raises(RuntimeError, match="clean"):
        REAL_ENSURE_CLEAN()
    monkeypatch.setitem(poc5.STARTUP, "code_changed_since_commit", False)
    monkeypatch.setattr(poc5.harness, "_git", lambda *_args: "different")
    with pytest.raises(RuntimeError, match="clean"):
        REAL_ENSURE_CLEAN()


def test_the_acceptance_seed_is_refused(monkeypatch):
    poc5.require_development_seed()
    monkeypatch.setattr(poc5, "SEED", poc5.ACCEPTANCE_SEED)
    with pytest.raises(RuntimeError, match="acceptance seed"):
        poc5.require_development_seed()


def test_hashes_are_canonical_and_detect_changes():
    assert poc5.array_sha256(np.arange(3, dtype="<i4")) == poc5.array_sha256(np.arange(3, dtype=">i4"))
    assert poc5.array_sha256(np.arange(3, dtype="<i4")) != poc5.array_sha256(np.array([0, 1, 3], dtype="<i4"))
    assert poc5.array_sha256(np.arange(3, dtype="<i4")) != poc5.array_sha256(np.arange(3, dtype="<i8"))
    ordered = sparse.csr_matrix((np.array([1, 2], dtype=np.float32), np.array([0, 2]), np.array([0, 2])), shape=(1, 3))
    shuffled = sparse.csr_matrix((np.array([2, 1], dtype=np.float32), np.array([2, 0]), np.array([0, 2])), shape=(1, 3))
    changed = sparse.csr_matrix((np.array([1, 3], dtype=np.float32), np.array([0, 2]), np.array([0, 2])), shape=(1, 3))
    assert poc5.matrix_sha256(ordered) == poc5.matrix_sha256(shuffled) != poc5.matrix_sha256(changed)
    assert poc5.groups_sha256(["a", "b"]) == hashlib.sha256(b'["a", "b"]').hexdigest()


# --- the standalone loader for Trial B -------------------------------------------------------------------

@pytest.fixture
def frozen_run(trial_run):
    snapshot, out, result, rows = trial_run
    return snapshot, out, result, rows, poc5.freeze(out, snapshot, expected_sha256=None)


def edit_json(path, change):
    document = read_json(path)
    change(document)
    path.write_text(json.dumps(document))


def test_frozen_loader_returns_what_the_trial_froze_at_any_commit_and_names_the_stories(frozen_run, tmp_path):
    snapshot, out, result, rows, _ = frozen_run
    own = poc5.frozen_populations(out)
    moved = tmp_path / "elsewhere/trial"
    shutil.copytree(out, moved)
    with pytest.raises(ValueError, match="current commit"):  # the trial's own check works only at its commit
        poc5.frozen_populations(moved)
    loaded = loader.load_frozen(moved)
    assert "ids" not in loaded and loaded["rule"] == result["selection"]["selected"] and loaded["groups"] == own["groups"]
    for name in ("candidate", "cogrouped", "separated"):
        assert loaded[name].keys() == own[name].keys()
        assert all(np.array_equal(loaded[name][key], own[name][key]) for key in own[name])
    assert loader.load_frozen(moved, snapshot=snapshot)["ids"] == [row["id"] for row in rows]


def test_frozen_loader_applies_the_same_selection_rule_as_the_trial():
    assert loader.ORDER == poc5.SELECTION_ORDER and loader.MAX_GROUP == poc5.MAX_GROUP
    tables = [{name: entry(10) for name in poc5.ARMS},
              {**{name: entry(10) for name in poc5.ARMS}, "linkage-0.5": entry(31), "dbscan-0.5": entry(30)},
              {"linkage-0.5": entry(None, status="refused"), "dbscan-0.5": entry(4, identical=False),
               "linkage-0.6": entry(40), "dbscan-0.6": entry(31), "linkage-0.7": entry(5), "dbscan-0.7": entry(1)},
              {name: entry(30) for name in poc5.ARMS}, {name: entry(31) for name in poc5.ARMS}, {}]
    for table in tables:
        assert loader.fixed_selection(table) == poc5.select_rule(table)["selected"]


def test_frozen_loader_refuses_a_changed_file_extra_files_and_changed_assignments_or_populations(frozen_run, tmp_path):
    _, out, _, _, _ = frozen_run

    def refused(name, change, match):
        copy = tmp_path / name
        shutil.copytree(out, copy)
        change(copy)
        with pytest.raises(ValueError, match=match):
            loader.load_frozen(copy)

    def flip_a_byte(folder):
        path = folder / "frozen/cogrouped_sim.npy"
        data = path.read_bytes()
        path.write_bytes(data[:-1] + bytes([data[-1] ^ 1]))

    def hide(folder, name):  # make the manifest list the changed file's new hash
        edit_json(folder / "frozen/frozen.json", lambda manifest: manifest["files"].update({name: poc5.digest(folder / "frozen" / name)}))

    def other_groups(folder):
        path = folder / "frozen/groups.json"
        groups = json.loads(path.read_text())
        groups[-1] = groups[0]
        path.write_text(json.dumps(groups))
        hide(folder, "groups.json")

    def other_candidates(folder):
        path = folder / "frozen/candidate_sim.npy"
        np.save(path, np.load(path)[::-1].copy())
        hide(folder, "candidate_sim.npy")

    refused("changed", flip_a_byte, "a frozen file was changed: cogrouped_sim.npy")
    refused("extra", lambda folder: (folder / "frozen/notes.txt").write_text("not listed"), "other files than its manifest lists")
    refused("groups", other_groups, "differ from their recorded hash")
    refused("candidates", other_candidates, "populations are not consistent")
    refused("count", lambda folder: edit_json(folder / "frozen/frozen.json", lambda manifest: manifest.update(
        cogrouped_pairs=manifest["cogrouped_pairs"] + 1)), "populations are not consistent")


def test_frozen_loader_binds_the_manifest_to_the_saved_result_and_selection(frozen_run, tmp_path):
    _, out, _, _, manifest = frozen_run

    def refused(name, change, match):
        copy = tmp_path / name
        shutil.copytree(out, copy)
        change(copy)
        with pytest.raises(ValueError, match=match):
            loader.load_frozen(copy)

    def manifest_edit(change):
        return lambda folder: edit_json(folder / "frozen/frozen.json", change)

    def one_more_line(name):
        return lambda folder: (folder / name).write_text((folder / name).read_text() + "\n")

    def too_large_selected_group(folder):  # a forged result whose digest the manifest also lists
        edit_json(folder / "result.json", lambda result: result["arms"][manifest["rule"]].update(largest_group=99))
        manifest_edit(lambda saved: saved.update(result_sha256=poc5.digest(folder / "result.json")))(folder)

    other = "0" * 64
    refused("result", one_more_line("result.json"), "result or selection differs")
    refused("selection", one_more_line("selection.json"), "result or selection differs")
    refused("manifest-selection", manifest_edit(lambda saved: saved["selection"].update(outcome="not met")),
            "does not match the saved selection")
    refused("fixed-rule", too_large_selected_group, "does not follow the fixed rule")
    refused("run-groups", manifest_edit(lambda saved: saved.update(run_groups_sha256=other)),
            "differ from the selected rule's saved groups")
    refused("candidates", manifest_edit(lambda saved: saved.update(candidate_sha256=other)),
            "candidate pairs differ from the saved result")
    refused("manifest-inputs", manifest_edit(lambda saved: saved["inputs"].update(documents_sha256=other)),
            "frozen inputs differ")
    refused("prepared-inputs", lambda folder: edit_json(folder / "inputs/inputs.json", lambda saved: saved.update(stories=1)),
            "frozen inputs differ")


def test_frozen_loader_refuses_another_snapshot_and_groups_not_named_by_their_first_member(frozen_run, tmp_path, monkeypatch):
    snapshot, out, _, rows, _ = frozen_run
    other = tmp_path / "other-snapshot"
    shutil.copytree(snapshot, other)
    with (other / "documents.jsonl").open("a", encoding="utf-8") as stream:
        stream.write((snapshot / "documents.jsonl").read_text(encoding="utf-8").splitlines()[0] + "\n")
    with pytest.raises(ValueError, match="differs from the one that was frozen"):
        loader.load_frozen(out, snapshot=other)
    repointed = tmp_path / "repointed"  # frozen.json made to name the other snapshot's documents file
    shutil.copytree(out, repointed)
    edit_json(repointed / "frozen/frozen.json", lambda saved: saved["inputs"].update(documents_sha256=poc5.digest(other / "documents.jsonl")))
    with pytest.raises(ValueError, match="frozen inputs differ"):
        loader.load_frozen(repointed, snapshot=other)
    ids = [row["id"] for row in rows]
    for wrong in (ids[::-1], ids[:-1]):
        monkeypatch.setattr(loader, "story_ids", lambda *_args, wrong=wrong: wrong)
        with pytest.raises(ValueError, match="name each group by its first member"):
            loader.load_frozen(out, snapshot=snapshot)


def test_frozen_loader_command_prints_counts_only_and_refuses_other_folders_and_an_env_file(
        frozen_run, tmp_path, monkeypatch, capsys):
    snapshot, out, _, _, manifest = frozen_run
    own = poc5.frozen_populations(out)
    monkeypatch.setenv("NEWS_ENV_FILE", "/nonexistent/x.env")
    monkeypatch.setattr(loader, "ALLOWED", out.parent)
    monkeypatch.setattr("sys.argv", ["poc5_frozen.py", str(out), "--snapshot", str(snapshot)])
    loader.main()
    counts = {"frozen_ok": True, "rule": manifest["rule"], "candidate_pairs": manifest["candidate_pairs"],
              "cogrouped_pairs": manifest["cogrouped_pairs"],
              "cogrouped_below_cosine_0.5": int((own["cogrouped"]["sim"].astype(np.float64) < 0.5).sum()),
              "separated_pairs": manifest["separated_pairs"]}
    assert json.loads(capsys.readouterr().out) == {**counts, "story_ids_checked": True}
    monkeypatch.setattr("sys.argv", ["poc5_frozen.py", str(out)])
    loader.main()
    assert json.loads(capsys.readouterr().out) == {**counts, "story_ids_checked": False}
    monkeypatch.setattr("sys.argv", ["poc5_frozen.py", str(tmp_path)])
    with pytest.raises(ValueError, match="private POC.5"):
        loader.main()
    monkeypatch.setenv("NEWS_ENV_FILE", "/dev/null")
    with pytest.raises(RuntimeError, match="NEWS_ENV_FILE"):
        loader.main()


# --- the independent check --------------------------------------------------------------------------

def test_independent_verifier_agrees_with_the_trial_including_the_frozen_evidence(trial_run, tmp_path):
    snapshot, out, result, _ = trial_run
    report = verify.recalculate(out, snapshot)
    assert report["verified"] and report["selected"] == result["selection"]["selected"]
    assert all(report["rules"][arm].get("independent_dbscan_equal") for arm in poc5.ARMS if arm.startswith("dbscan"))
    properties = [report["rules"][arm]["linkage_properties"] for arm in poc5.ARMS if arm.startswith("linkage")]
    assert len(properties) == 3 and all(entry["groups_inside_one_piece"] and entry["mergeable_group_pairs"] == 0
                                         and entry["groups_above_the_distance_cut"] == 0
                                         and entry["groups_with_a_forbidden_pair"] == 0 for entry in properties)
    assert any(entry["adjacent_group_pairs_checked"] > 0 for entry in properties)
    for arm in poc5.ARMS:
        if arm.startswith("linkage"):
            kept = result["arms"][arm]["kept_from_today"]
            assert report["rules"][arm]["lost_from_today"]["total"] == kept["today_pairs"] - kept["pairs_kept_together"]
    poc5.freeze(out, snapshot, expected_sha256=None)
    forged = tmp_path / "forged-manifest"
    shutil.copytree(out, forged)
    edit_json(forged / "frozen/frozen.json", lambda manifest: manifest["inputs"].update(documents_sha256="0" * 64))
    with pytest.raises(AssertionError, match="frozen manifest inputs"):
        verify.recalculate(forged, snapshot)
    after = verify.recalculate(out, snapshot)
    assert after["frozen"]["rule"] == result["selection"]["selected"] and after["frozen"]["cogrouped_pairs"] > 0
    rows = verify.public_rows(after, read_json(out / "result.json"), out)
    assert rows[0].startswith("| Rule | Groups |") and sum(row.startswith("| today |") for row in rows) == 3
    assert sum(row.startswith("| linkage-") for row in rows) == 12 and sum(row.startswith("| dbscan-") for row in rows) == 12
    assert any(row.startswith("- **Selection:** ") for row in rows) and any(row.startswith("- **Frozen for Trial B") for row in rows)
    assert any(poc5.digest(out / "result.json") in row for row in rows)
    header = next(n for n, row in enumerate(rows) if row.startswith("| Rule | Groups of 2 |"))
    assert [row.split(" | ")[0] for row in rows[header + 2:header + 9]] == [f"| {rule}" for rule in ("today", *poc5.ARMS)]
    lost = [row for row in rows if row.startswith("- **Today's grouped pairs not kept by linkage-")]
    assert len(lost) == 3 and all("allowed but kept apart" in row for row in lost)
    fake_root, fake_folder = fake_evidence(tmp_path / "evidence")
    after["final"] = verify.final_checks(FINAL, fake_root, fake_folder, file=fake_file(), changed=no_change)
    with_final = verify.public_rows(after, read_json(out / "result.json"), out)
    assert with_final[:len(rows)] == rows and with_final[len(rows):] == verify.final_rows(after["final"])


def test_verifier_rejects_changed_numbers_hashes_groups_pairs_and_selection(trial_run, tmp_path):
    snapshot, out, result, _ = trial_run

    def tampered(name, change):
        copy = tmp_path / name
        shutil.copytree(out, copy)
        change(copy)
        with pytest.raises(AssertionError):
            verify.recalculate(copy, snapshot)

    def edit_result(change):
        def apply(folder):
            document = read_json(folder / "result.json")
            change(document)
            (folder / "result.json").write_text(json.dumps(document))
        return apply

    tampered("number", edit_result(lambda d: d["arms"]["linkage-0.5"].update(
        grouped_stories=d["arms"]["linkage-0.5"]["grouped_stories"] + 1)))
    tampered("count", edit_result(lambda d: d["pairs"]["counts"].update(raw_pairs=d["pairs"]["counts"]["raw_pairs"] + 1)))
    tampered("selection", edit_result(lambda d: d["selection"].update(selected="dbscan-0.7")))

    def other_matrix_hash(folder):
        saved = read_json(folder / "inputs/inputs.json")
        (folder / "inputs/inputs.json").write_text(json.dumps({**saved, "matrix_sha256": "0" * 64}))

    def other_pairs(folder):
        path = folder / "runs/pairs/r1/candidate_sim.npy"
        np.save(path, np.load(path)[::-1].copy())

    def other_groups(folder):
        path = folder / "runs/linkage-0.5/r1/groups.json"
        groups = json.loads(path.read_text())
        groups[-1] = groups[0]
        path.write_text(json.dumps(groups))

    tampered("matrix", other_matrix_hash)
    tampered("pairs", other_pairs)
    tampered("groups", other_groups)


def test_verifier_checks_average_linkage_properties_directly():
    vectors = np.array([plane(angle) for angle in (0, 22, 44, 66, 88)])
    rows = rows_for(["P"] * 5)
    matrix = sparse.csr_matrix(vectors.astype(np.float32))
    stories = verify.stories_from(rows, matrix)
    scan = verify.independent_scan(rows, matrix, stories)

    def properties(rep, cut=0.7):
        return verify.linkage_properties(np.array(rep), cut, matrix, stories, scan)

    good = properties([0, 0, 2, 2, 2])
    assert good["groups_inside_one_piece"] and good["mergeable_group_pairs"] == 0
    assert good["groups_above_the_distance_cut"] == 0 and good["groups_with_a_forbidden_pair"] == 0
    assert properties([0, 0, 0, 0, 0])["groups_above_the_distance_cut"] == 1  # a single-link chain is too loose
    assert properties([0, 1, 2, 3, 4])["mergeable_group_pairs"] > 0  # two groups that could still merge
    far = rows_for(["P", "Q"], [timedelta(0), timedelta(hours=100)])
    far_matrix = sparse.csr_matrix(np.ones((2, 1), dtype=np.float32))
    far_stories = verify.stories_from(far, far_matrix)
    far_scan = verify.independent_scan(far, far_matrix, far_stories)
    outside = verify.linkage_properties(np.array([0, 0]), 0.5, far_matrix, far_stories, far_scan)
    assert outside["groups_with_a_forbidden_pair"] == 1 and not outside["groups_inside_one_piece"]


def test_verifier_hashes_match_the_trial_definitions():
    arrays = [np.arange(5, dtype=np.int32), np.array([1.5, 2.5], dtype=np.float32), np.array([True, False]),
              np.zeros((2, 3), dtype=np.int64)]
    for array in arrays:
        assert verify.array_sha(array) == poc5.array_sha256(array)
    ordered = sparse.csr_matrix((np.array([1, 2], dtype=np.float32), np.array([0, 2]), np.array([0, 2])), shape=(1, 3))
    shuffled = sparse.csr_matrix((np.array([2, 1], dtype=np.float32), np.array([2, 0]), np.array([0, 2])), shape=(1, 3))
    assert verify.matrix_sha(shuffled) == verify.matrix_sha(ordered) == poc5.matrix_sha256(shuffled)
    i, j, sim = np.array([0, 1], dtype=np.int32), np.array([1, 2], dtype=np.int32), np.array([0.5, 0.75], dtype=np.float32)
    assert verify.pairs_sha(i, j, sim) == poc5.pairs_sha256(i, j, sim)
    assert verify.list_sha(["a", "b"]) == poc5.groups_sha256(["a", "b"])


def test_verifier_reimplements_todays_rule_including_exact_twins(tmp_path, save_documents):
    _, rows = made_up_snapshot(save_documents, tmp_path)
    rows[40]["content_hash"] = rows[30]["content_hash"]  # twins that only the exact merges can join
    rows[50]["normalized_url"] = rows[45]["normalized_url"]
    matrix = poc5.harness.grouping_matrix(rows)
    scan = verify.independent_scan(rows, matrix, verify.stories_from(rows, matrix))
    own = verify.todays_groups(rows, scan["passing"])
    assert own == story_groups(rows, matrix)
    assert own[40] == own[30] and own[50] == own[45]


def test_verifier_metrics_match_the_trial_on_random_groupings():
    rng = np.random.default_rng(2)
    count = 60
    rows = rows_for([f"P{k}" for k in rng.integers(0, 4, count)],
                    [timedelta(hours=float(h)) for h in rng.integers(0, 120, count)],
                    verified=[n % 7 != 0 for n in range(count)])
    matrix = sparse.csr_matrix(np.ones((count, 1), dtype=np.float32))
    stories, other = poc5.build_stories(rows, matrix), verify.stories_from(rows, matrix)
    for _ in range(6):
        rep, today = poc5.canonical(rng.integers(0, 12, count)), poc5.canonical(rng.integers(0, 12, count))
        assert verify.metrics_of(rep, other) == poc5.group_metrics(rep, stories)
        assert verify.forbidden_counts(rep, other) == poc5.forbidden_report(rep, stories)
        assert verify.kept_counts(today, rep) == poc5.kept_together(today, rep)


def test_verifier_splits_the_pairs_a_rule_did_not_keep_from_today_by_reason():
    offsets = [timedelta(0), timedelta(hours=20), timedelta(hours=20) + MICRO, timedelta(hours=48),
               timedelta(hours=48) + MICRO, timedelta(hours=5), timedelta(hours=100)]
    rows = rows_for(["P", "P", "P", "Q", "Q", "R", "P"], offsets, verified=[True] * 5 + [False, True])
    stories = verify.stories_from(rows, sparse.csr_matrix(np.ones((7, 1), dtype=np.float32)))
    together = np.zeros(7, dtype=np.int64)  # today's rule joined all seven: 21 pairs
    # Excluded: the 6 pairs of story 5. More than 48 h apart: story 6 with stories 0 to 4 (judged before the guard,
    # though 0, 1 and 2 share its publisher) and story 0 with story 4. Blocked: P at 0 h and at 20 h + 1 microsecond.
    # The other 8, including P at exactly 20 h and Q at exactly 48 h, are allowed.
    assert verify.lost_reasons(together, np.arange(7), stories) == {
        "excluded_story": 6, "more_than_48_h_apart": 6, "blocked_by_guard": 1, "allowed_but_kept_apart": 8, "total": 21}
    kept = np.array([0, 0, 2, 3, 4, 5, 6])  # stories 0 and 1 stay together: that pair is no longer lost
    assert verify.lost_reasons(together, kept, stories) == {
        "excluded_story": 6, "more_than_48_h_apart": 6, "blocked_by_guard": 1, "allowed_but_kept_apart": 7, "total": 20}
    assert verify.lost_reasons(np.arange(7), np.arange(7), stories)["total"] == 0  # today grouped nothing


def test_verifier_dbscan_reference_matches_the_trial_function():
    rng = random.Random(5)
    for _ in range(30):
        n = rng.randint(4, 16)
        edges = sorted({tuple(sorted(pair)) for pair in
                        ((rng.randrange(n), rng.randrange(n)) for _ in range(rng.randint(0, 3 * n))) if pair[0] != pair[1]})
        ei = np.array([a for a, _ in edges], dtype=np.int32)
        ej = np.array([b for _, b in edges], dtype=np.int32)
        sim = np.array([rng.uniform(0.5, 1.0) for _ in edges], dtype=np.float32)
        assert verify.reference_dbscan(n, ei, ej, sim, 0.5).tolist() == poc5.dbscan_groups(n, ei, ej, sim, 0.5)["rep"].tolist()


def test_verifier_refuses_other_folders_and_an_existing_env_file(tmp_path, monkeypatch):
    monkeypatch.setenv("NEWS_ENV_FILE", "/nonexistent/x.env")
    monkeypatch.setattr("sys.argv", ["poc5_verify.py", str(tmp_path), "--output", str(tmp_path / "v.json")])
    with pytest.raises(ValueError, match="private POC.5"):
        verify.main()
    monkeypatch.setenv("NEWS_ENV_FILE", "/dev/null")
    with pytest.raises(RuntimeError, match="NEWS_ENV_FILE"):
        verify.main()


# --- the final checks the verifier reads back ---------------------------------------------------------

FINAL = "f" * 40


def fake_evidence(base, *, tests=62):
    root = base / "aaaaaaa/trial"
    root.mkdir(parents=True)
    root.joinpath("result.json").write_text(json.dumps({"measured": {"commit": "a" * 40}}))
    root.parent.joinpath("mutations.json").write_text(json.dumps({"tests": 46}))
    root.parent.joinpath("ml-test.log").write_text("5 passed in 1s\n630 passed, 14 skipped, 88 warnings in 66.28s (0:01:06)\n")
    folder = base / FINAL[:7]
    folder.mkdir()
    records = [{"test": f"test_{n}", "variant": 1, "file": "poc/x.py", "mutation_caught": True} for n in range(90)]
    documents = {
        "mutations.json": {"tests": tests, "tests_mutated": tests, "mutations": 90, "caught": 90, "only": None,
                           "records": records, "temporary_files_removed": True},
        "rehearsal.json": {"synthetic": True, "verified": True, "temporary_files_removed": True, "articles": 50_000,
                           "outcome": "selected", "runs_each": 1, "elapsed_seconds": 660.0, "load_average_before": [3.2, 4.0, 4.1]},
        "stress.json": {"synthetic": True, "status": "ok", "stories": 20_000, "bound": 20_000, "chain_edges": 19_999,
                        "seconds": 6.35, "peak_memory_bytes": 3_683_565_568, "load_average_before": [4.0, 5.0, 4.2],
                        "details": {"pieces": 1, "largest_piece": 20_000, "audited_pairs": 64}},
    }
    for name, document in documents.items():
        folder.joinpath(name).write_text(json.dumps(document))
    folder.joinpath("ml-test.log").write_text(f"{630 + tests - 46} passed, 14 skipped, 90 warnings in 70.01s (0:01:10)\n")
    return root, folder


def fake_file(*, tests=62, differs=None, missing=None):
    def file(commit, path):
        if path == missing:
            return None
        if path == verify.REVIEWED_CODE[-1]:
            return "".join(f"def test_{n}():\n    pass\n" for n in range(tests)).encode()
        return f"{path} {'changed' if path == differs and commit == FINAL else 'same'}".encode()
    return file


def no_change(*_args):
    return []


def test_verifier_reads_the_pytest_summary_counts():
    assert verify.pytest_summary_counts("1 passed in 1s\n630 passed, 14 skipped, 88 warnings in 66.28s (0:01:06)\n") == {
        "passed": 630, "skipped": 14, "failed": 0, "error": 0}
    assert verify.pytest_summary_counts("== 3 failed, 640 passed, 2 skipped, 2 errors in 70s ==") == {
        "passed": 640, "skipped": 2, "failed": 3, "error": 2}


def test_verifier_reads_back_the_final_checks_from_saved_files_and_git(tmp_path):
    root, folder = fake_evidence(tmp_path)
    final = verify.final_checks(FINAL, root, folder, file=fake_file(), changed=no_change)
    assert (final["tests"], final["tests_measured"], final["passed"], final["passed_measured"], final["mutations"]) == (
        62, 46, 646, 630, 90)
    reviewed = verify.REVIEWED_CODE[0]
    assert final["code"][reviewed] == hashlib.sha256(f"{reviewed} same".encode()).hexdigest()
    assert final["files"]["ml-test.log"] == poc5.digest(folder / "ml-test.log")
    rows = "\n".join(verify.final_rows(final))
    for expected in ("**646 passed, 14 skipped**", "The difference of 16 is the new POC.5 tests: 46 then, 62 now",
                     "62 tests and 90 mutations, all caught", "in 11.0 min", "load average before it was 3.2",
                     "in 6.35 s and peaked at 3.68 GB (3,683,565,568 bytes)", "chain of 19,999 candidate pairs",
                     "load average before it was 4.0", f"`{FINAL}`", "`a687574`"):
        assert expected in rows


def test_verifier_refuses_final_checks_that_do_not_add_up(tmp_path):
    def refused(name, match, change=lambda folder: None, *, commit=FINAL, file=None, changed=no_change):
        root, folder = fake_evidence(tmp_path / name)
        change(folder)
        with pytest.raises(AssertionError, match=match):
            verify.final_checks(commit, root, folder, file=file or fake_file(), changed=changed)

    def edit(name, **changes):
        return lambda folder: edit_json(folder / name, lambda document: document.update(changes))

    def log(text):
        return lambda folder: (folder / "ml-test.log").write_text(text)

    refused("folder", "folder named for the final commit", commit="e" * 40)
    refused("short", "folder named for the final commit", commit=FINAL[:7])
    refused("trial-code", "differs from the measured commit", file=fake_file(differs="ml/poc/harness.py"))
    refused("src", "differs from main", changed=lambda *_args: ["ml/src/newsrec/model.py"])
    refused("git", "differs from main", changed=lambda *_args: None)
    refused("missing", "missing from the final commit", file=fake_file(missing="ml/poc/poc5_frozen.py"))
    refused("only", "mutation check is not complete", edit("mutations.json", only="frozen"))
    refused("tests-mutated", "mutation check is not complete", edit("mutations.json", tests_mutated=61))
    refused("caught", "mutation check is not complete", edit("mutations.json", caught=89))
    refused("not-caught", "mutation check is not complete", lambda folder: edit_json(
        folder / "mutations.json", lambda document: document["records"][3].update(mutation_caught=False)))
    refused("failed", "test counts do not add up", log("1 failed, 646 passed, 14 skipped in 70s\n"))
    refused("error", "test counts do not add up", log("646 passed, 14 skipped, 1 error in 70s\n"))
    refused("skipped", "test counts do not add up", log("646 passed, 13 skipped in 70s\n"))
    refused("passed", "test counts do not add up", log("645 passed, 14 skipped in 70s\n"))
    refused("rehearsal", "rehearsal did not pass", edit("rehearsal.json", verified=False))
    refused("stress", "did not reach the bound", edit("stress.json", status="refused"))
