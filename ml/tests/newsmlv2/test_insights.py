"""Unsupervised analysis: k choice, itemset miners, same-event coverage, and the extra methods."""

from __future__ import annotations

from itertools import combinations

import numpy as np
from sklearn.preprocessing import normalize

from newsrec import insights, rules
from newsrec.api import create_app


def _brute_force(baskets, min_count, max_len=3):
    counts = {}
    for basket in baskets:
        for size in range(1, max_len + 1):
            for combo in combinations(sorted(basket), size):
                counts[frozenset(combo)] = counts.get(frozenset(combo), 0) + 1
    return {itemset: count for itemset, count in counts.items() if count >= min_count}


def test_apriori_and_fpgrowth_agree_with_brute_force():
    rng = np.random.default_rng(3)
    vocabulary = [f"w{i}" for i in range(12)]
    baskets = [frozenset(rng.choice(vocabulary, size=int(rng.integers(1, 6)), replace=False)) for _ in range(300)]
    baskets += [frozenset({"rbi", "repo", "rate"})] * 20 + [frozenset({"rbi", "inflation"})] * 5
    expected = _brute_force(baskets, 6)
    assert rules.apriori(baskets, 6) == expected
    assert rules.fpgrowth(baskets, 6) == expected


def test_association_rules_report_support_confidence_and_lift():
    baskets = [frozenset({"wicket", "test"})] * 8 + [frozenset({"test"})] * 2 + [frozenset({"film"})] * 10
    itemsets = rules.apriori(baskets, 2)
    found = rules.association_rules(itemsets, len(baskets), min_confidence=0.5, min_lift=1.5)
    rule = next(r for r in found if r["antecedent"] == ["wicket"])
    assert rule["consequent"] == ["test"] and rule["confidence"] == 1.0
    assert rule["support"] == 0.4 and rule["lift"] == 2.0


def test_choose_k_finds_well_separated_groups():
    rng = np.random.default_rng(0)
    centres = normalize(rng.normal(size=(6, 16)))
    points = normalize(np.vstack([centre + rng.normal(scale=0.05, size=(80, 16)) for centre in centres]))
    k, report = insights.choose_k(points.astype(np.float32))
    assert k == 6
    assert report["chosen_k"] == 6 and len(report["sweep"]) == len(insights.K_RANGE)
    assert all({"k", "wcss", "silhouette"} <= set(row) for row in report["sweep"])


def test_event_coverage_counts_other_outlets_within_the_window():
    vectors = normalize(np.array([[1, 0], [1, 0.01], [1, 0.02], [0, 1]], dtype=np.float32))
    rows = [
        {"publisher": "A", "published_at": "2026-12-01T00:00:00+00:00"},
        {"publisher": "B", "published_at": "2026-12-01T12:00:00+00:00"},
        {"publisher": "C", "published_at": "2026-12-09T00:00:00+00:00"},  # same words, a week later
        {"publisher": "D", "published_at": "2026-12-01T00:00:00+00:00"},  # same day, other subject
    ]
    assert insights.event_coverage(vectors, rows).tolist() == [2, 2, 1, 1]


def test_popular_method_and_explanations_need_no_analysis_files(index):
    assert index.methods == ["tfidf", "svd", "neural", "popular"]
    page = index.recommend({"method": "popular", "limit": 3})
    assert page["items"] and all(item["reason"] == "Widely covered" for item in page["items"])
    assert all("outlet" in item["why"] for item in page["items"])
    liked = index.rows[0]["id"]
    related = index.recommend({"method": "tfidf", "liked": [liked], "limit": 2})
    assert all(item["why"].startswith("Close to") for item in related["items"])


def test_analysis_endpoints_answer_404_for_snapshots_without_analysis(index):
    client = create_app(index, api_key="").test_client()
    assert client.get("/v1/insights").status_code == 404
    assert client.get("/v1/map").status_code == 404
