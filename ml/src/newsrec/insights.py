"""Unsupervised analysis of a trained snapshot, saved beside it for the ranker and the reader.

* choose k for K-Means from a WCSS (elbow) and silhouette sweep, then fit the threads;
* compare K-Means with agglomerative clustering and DBSCAN on one shared sample;
* compare cosine, Euclidean, Manhattan and Minkowski neighbours;
* popularity from how many outlets covered each story group;
* collaborative filtering trained on simulated readers, evaluated against the other methods;
* association rules over article keywords, mined with Apriori and FP-Growth;
* a 2-D thread map from PCA and t-SNE.

The classifier's topics, when the snapshot has them, are used only to *evaluate*:
nothing here trains on them. Simulated readers are synthetic and labelled as such.
"""

from __future__ import annotations

import math
import time
from collections import Counter
from datetime import datetime
from pathlib import Path
from typing import Any

import joblib
import numpy as np
from scipy import sparse
from sklearn.cluster import DBSCAN, AgglomerativeClustering, MiniBatchKMeans
from sklearn.decomposition import PCA, TruncatedSVD
from sklearn.manifold import TSNE
from sklearn.metrics import (
    adjusted_rand_score, davies_bouldin_score, normalized_mutual_info_score, silhouette_score,
)
from sklearn.metrics.pairwise import pairwise_distances
from sklearn.neighbors import NearestNeighbors
from sklearn.preprocessing import normalize
from threadpoolctl import threadpool_limits

from . import rules
from .data import SEED, digest, documents, read_json, write_json

K_RANGE = range(4, 17)
SAMPLE = 3000
MAP_POINTS = 1500
METRIC_QUERIES = 300
METRIC_POOL = 5000
READERS = 1500
EVAL_READERS = 300
TOP_N = 10
EVENT_SIMILARITY = 0.8  # SVD cosine; 0.7 matched unrelated stories that shared a league name
EVENT_DAYS = 2
# Headline filler that says nothing about a thread's subject.
FILLER = frozenset("""
    says said say saying like likes gets get got day days new year years time times just make makes
    know want need inside high watch look looks back big good best week today know set sets amid
""".split())
UNLABELLED = ("", "unsorted")
OUTPUTS = (
    "clusters.joblib", "assignments.npy", "topics.json", "collab.npy",
    "terms.json", "popularity.npy", "insights.json", "map.json",
)


def _knee(x: np.ndarray, y: np.ndarray) -> int:
    """Index of the point farthest from the chord joining the curve's ends (kneedle)."""
    if len(x) < 3:
        return 0
    xs = (x - x[0]) / ((x[-1] - x[0]) or 1.0)
    ys = (y - y.min()) / (np.ptp(y) or 1.0)
    rise = ys[-1] - ys[0]
    distance = np.abs(rise * xs - (ys - ys[0])) / math.hypot(rise, 1.0)
    return int(np.argmax(distance))


def _sample(n: int, size: int, rng: np.random.Generator) -> np.ndarray:
    return np.sort(rng.choice(n, size=min(size, n), replace=False))


# choose_k
#
# Description: Sweep k for K-Means and pick it from the silhouette score, or the WCSS
# elbow when the silhouette has no peak.
#
# Params:
# train_vectors - Unit-length autoencoder vectors of the training stories.
def choose_k(train_vectors: np.ndarray) -> tuple[int, dict[str, Any]]:
    """Fit K-Means for every k in range; keep the best silhouette and report the WCSS elbow."""
    n = len(train_vectors)
    ks = [k for k in K_RANGE if k <= max(2, n // 3)] or [2]
    sweep = []
    for k in ks:
        fitted = MiniBatchKMeans(n_clusters=k, random_state=SEED, n_init=3, batch_size=1024).fit(train_vectors)
        if len(set(fitted.labels_)) < 2:
            continue
        silhouette = silhouette_score(
            train_vectors, fitted.labels_, sample_size=min(SAMPLE, n), random_state=SEED
        )
        sweep.append({"k": k, "wcss": round(float(fitted.inertia_), 4), "silhouette": round(float(silhouette), 4)})
    if not sweep:
        raise ValueError("too few distinct article representations to cluster")
    best = max(sweep, key=lambda row: (row["silhouette"], -row["k"]))
    elbow = sweep[_knee(
        np.array([row["k"] for row in sweep], float), np.array([row["wcss"] for row in sweep], float)
    )]["k"]
    # A best score at the largest k tried is no peak: silhouette often keeps creeping up on text.
    peaked = best["k"] != sweep[-1]["k"] or len(sweep) < 3
    chosen = best["k"] if peaked else elbow
    rule = (
        "k with the highest silhouette score" if peaked
        else "silhouette still rising at the largest k tried, so the WCSS elbow is used"
    )
    return chosen, {
        "sweep": sweep, "chosen_k": chosen, "elbow_k": elbow, "silhouette_k": best["k"], "rule": rule,
    }


# fit_threads
#
# Description: Fit the served K-Means threads and label each with its most distinctive
# words.
#
# Params:
# vectors - Unit-length autoencoder vectors of every story.
# train_mask - True for stories in the training split.
# k - Number of threads.
# matrix - TF-IDF matrix of every story.
# vocabulary - TF-IDF feature names.
# rows - Snapshot rows, for story IDs.
def fit_threads(
    vectors: np.ndarray, train_mask: np.ndarray, k: int, matrix: sparse.csr_matrix,
    vocabulary: np.ndarray, rows: list[dict],
) -> tuple[MiniBatchKMeans, np.ndarray, list[dict]]:
    """The served threads: K-Means on training rows, labelled by their most distinctive words."""
    clusters = MiniBatchKMeans(n_clusters=k, random_state=SEED, n_init=5, batch_size=512).fit(vectors[train_mask])
    assignments = clusters.predict(vectors)
    overall = np.asarray(matrix.mean(axis=0)).ravel()
    # Label words must be plain words that are not everywhere ("says", "day", "india").
    share = np.asarray((matrix > 0).mean(axis=0)).ravel()
    usable = np.array([
        " " not in term and term.isalpha() and len(term) > 2 and term not in FILLER for term in vocabulary
    ]) & (share <= 0.06)
    topics = []
    for cluster in range(k):
        positions = np.flatnonzero(assignments == cluster)
        if not len(positions):
            continue
        # Distinctive, not merely frequent: "says" is common everywhere, so it scores near zero.
        lift = np.asarray(matrix[positions].mean(axis=0)).ravel() - overall
        if usable.sum() >= 3:
            lift[~usable] = -np.inf
        terms = [str(vocabulary[i]) for i in np.argsort(-lift)[:3]]
        centroid = normalize(clusters.cluster_centers_[cluster:cluster + 1])[0]
        representatives = positions[np.argsort(-(vectors[positions] @ centroid))[:12]]
        topics.append({
            "id": str(cluster), "label": " / ".join(terms), "keywords": terms, "count": len(positions),
            "representatives": [rows[int(i)]["id"] for i in representatives],
        })
    return clusters, assignments, topics


def _agreement(labels: np.ndarray, categories: np.ndarray | None) -> dict[str, float]:
    if categories is None:
        return {}
    known = ~np.isin(categories, UNLABELLED) & (labels >= 0)
    if known.sum() < 20 or len(set(categories[known])) < 2:
        return {}
    return {
        "ari": round(float(adjusted_rand_score(categories[known], labels[known])), 4),
        "nmi": round(float(normalized_mutual_info_score(categories[known], labels[known])), 4),
    }


# compare_clusterers
#
# Description: Run K-Means, two agglomerative linkages and DBSCAN on one sample and
# score them.
#
# Params:
# vectors - Unit-length autoencoder vectors of every story.
# k - Number of groups for the methods that need one.
# categories - Classifier topics for evaluation, or None.
def compare_clusterers(vectors: np.ndarray, k: int, categories: np.ndarray | None) -> dict[str, Any]:
    """K-Means, Ward and average-linkage agglomerative, and DBSCAN on the same sample."""
    rng = np.random.default_rng(SEED)
    idx = _sample(len(vectors), SAMPLE, rng)
    sample = vectors[idx]
    sample_categories = None if categories is None else categories[idx]
    neighbours = min(5, len(sample) - 1)
    distances = NearestNeighbors(n_neighbors=neighbours + 1, metric="cosine").fit(sample).kneighbors(sample)[0][:, -1]
    curve = np.sort(distances)
    eps = max(float(curve[_knee(np.arange(len(curve), dtype=float), curve)]), 1e-3)
    candidates = [
        ("K-Means", {"k": k}, lambda: MiniBatchKMeans(
            n_clusters=k, random_state=SEED, n_init=3, batch_size=1024).fit_predict(sample)),
        ("Agglomerative (Ward)", {"k": k}, lambda: AgglomerativeClustering(
            n_clusters=k, linkage="ward").fit_predict(sample)),
        ("Agglomerative (average, cosine)", {"k": k}, lambda: AgglomerativeClustering(
            n_clusters=k, linkage="average", metric="cosine").fit_predict(sample)),
        ("DBSCAN", {"eps": round(eps, 4), "min_samples": neighbours}, lambda: DBSCAN(
            eps=eps, min_samples=neighbours, metric="cosine").fit_predict(sample)),
    ]
    results = []
    for name, params, fit in candidates:
        started = time.perf_counter()
        labels = np.asarray(fit())
        seconds = time.perf_counter() - started
        clustered = labels >= 0
        found = len(set(labels[clustered]))
        row: dict[str, Any] = {
            "name": name, "params": params, "clusters": found,
            "noise_share": round(float(1 - clustered.mean()), 4), "seconds": round(seconds, 3),
            "largest_share": round(float(Counter(labels[clustered]).most_common(1)[0][1] / len(labels)), 4)
            if found else 0.0,
        }
        if 2 <= found < clustered.sum():
            row["silhouette"] = round(float(silhouette_score(sample[clustered], labels[clustered], metric="cosine")), 4)
            row["davies_bouldin"] = round(float(davies_bouldin_score(sample[clustered], labels[clustered])), 4)
        row.update(_agreement(labels, sample_categories))
        results.append(row)
    step = max(1, len(curve) // 60)
    return {
        "sample": len(idx), "methods": results,
        "kdistance": [round(float(value), 4) for value in curve[::step]],
        "eps_rule": f"knee of the sorted distance to each point's {neighbours}th nearest neighbour",
        "space": "64-number autoencoder vectors, unit length",
    }


# compare_metrics
#
# Description: Score four distance measures by how often nearest neighbours share a
# classifier topic.
#
# Params:
# spaces - Named feature matrices to compare in.
# groups - Story group of each story; copies are excluded.
# categories - Classifier topics, or None to skip.
def compare_metrics(
    spaces: dict[str, np.ndarray], groups: np.ndarray, categories: np.ndarray | None,
) -> dict[str, Any] | None:
    """Which distance finds neighbours with the same classifier topic most often (P@5)?"""
    if categories is None:
        return None
    known = np.flatnonzero(~np.isin(categories, UNLABELLED))
    if len(known) < 50:
        return None
    rng = np.random.default_rng(SEED)
    pool = np.sort(rng.choice(known, size=min(METRIC_POOL, len(known)), replace=False))
    queries = rng.choice(pool, size=min(METRIC_QUERIES, len(pool)), replace=False)
    metrics = (
        ("Cosine", {"metric": "cosine"}), ("Euclidean", {"metric": "euclidean"}),
        ("Manhattan", {"metric": "manhattan"}), ("Minkowski (p = 3)", {"metric": "minkowski", "p": 3}),
    )
    out = {}
    for space, features in spaces.items():
        rows = []
        for name, options in metrics:
            started = time.perf_counter()
            distance = pairwise_distances(features[queries], features[pool], **options)
            hits = []
            for row, query in enumerate(queries):
                values = distance[row].copy()
                values[groups[pool] == groups[query]] = np.inf
                top = np.argpartition(values, 5)[:5]
                hits.append(float(np.mean(categories[pool][top] == categories[query])))
            rows.append({
                "metric": name, "same_topic_at_5": round(float(np.mean(hits)), 4),
                "seconds": round(time.perf_counter() - started, 3),
            })
        out[space] = rows
    return {
        "queries": len(queries), "pool": len(pool), "spaces": out,
        "label_note": "Same classifier topic among the 5 nearest stories, other copies of a story excluded.",
    }


# event_coverage
#
# Description: Count, for each story, how many outlets ran a story about the same
# event: SVD cosine of at least EVENT_SIMILARITY, published within EVENT_DAYS.
# Story groups only join near-identical copies, so they undercount coverage.
#
# Params:
# unit_svd - Unit-length SVD vectors, one row per story.
# rows - Snapshot rows, for publishers and publication times.
def event_coverage(unit_svd: np.ndarray, rows: list[dict]) -> np.ndarray:
    """
    Algorithm:
    1. Map publishers to integers and take each story's publication time.
    2. In blocks of 1,024 stories, find close, recent stories from other outlets.
    3. Count the distinct outlets, plus the story's own.
    """
    outlets = np.unique([row["publisher"] for row in rows], return_inverse=True)[1]
    moments = np.array([
        datetime.fromisoformat(row.get("published_at") or row["collected_at"]).timestamp() for row in rows
    ])
    out = np.ones(len(rows), dtype=np.int32)
    window = EVENT_DAYS * 86_400
    for start in range(0, len(rows), 1024):
        block = slice(start, start + 1024)
        near = (
            (unit_svd[block] @ unit_svd.T >= EVENT_SIMILARITY)
            & (np.abs(moments[block, None] - moments[None, :]) <= window)
            & (outlets[block, None] != outlets[None, :])
        )
        for offset, row in enumerate(near):
            out[start + offset] = 1 + len(np.unique(outlets[row]))

    ### Returns 1 plus the number of other outlets that covered the same event.
    return out


# popularity
#
# Description: Summarise coverage: the most covered stories and the single-outlet
# share.
#
# Params:
# rows - Snapshot rows.
# groups - Story group of each story.
# counts - Same-event outlet count of each story.
def popularity(rows: list[dict], groups: list[str], counts: np.ndarray) -> dict[str, Any]:
    seen: set[str] = set()
    top = []
    for i in np.argsort(-counts, kind="stable"):
        if groups[i] in seen:
            continue
        seen.add(groups[i])
        top.append({"id": rows[int(i)]["id"], "title": rows[int(i)]["title"][:140], "outlets": int(counts[i])})
        if len(top) == 10:
            break
    first: dict[str, int] = {}
    for i, group in enumerate(groups):
        first.setdefault(group, i)
    per_group = counts[list(first.values())]
    return {
        "top": top, "story_groups": len(per_group),
        "single_outlet_share": round(float(np.mean(per_group == 1)), 4),
        "max_outlets": int(per_group.max()),
        "rule": (
            f"outlets that ran a similar story (SVD cosine ≥ {EVENT_SIMILARITY}) within {EVENT_DAYS} days; "
            "recent stories are boosted in news windows"
        ),
    }


# simulate_readers
#
# Description: Make synthetic readers with favourite interests, for collaborative
# filtering.
#
# Params:
# interests - Interest key of each story: classifier topic or thread.
# weights - Relative chance of each story being liked.
# rng - Seeded random generator.
# readers - How many readers to simulate.
def simulate_readers(
    interests: np.ndarray, weights: np.ndarray, rng: np.random.Generator, readers: int = READERS,
) -> list[np.ndarray]:
    """Synthetic readers: 1-3 favourite interests, 85% of likes from them, the rest exploration."""
    by_interest: dict[str, np.ndarray] = {
        key: np.flatnonzero(interests == key) for key in sorted(set(interests.tolist()))
    }
    keys = list(by_interest)
    sizes = np.array([len(by_interest[key]) for key in keys], float)
    everything = np.arange(len(interests))
    overall = weights / weights.sum()
    out = []
    for _ in range(readers):
        favourites = rng.choice(len(keys), size=min(len(keys), int(rng.integers(1, 4))), replace=False,
                                p=sizes / sizes.sum())
        wanted = int(rng.integers(15, 41))
        liked: set[int] = set()
        for _ in range(wanted * 3):
            if len(liked) >= wanted:
                break
            if rng.random() < 0.85:
                pool = by_interest[keys[int(rng.choice(favourites))]]
                p = weights[pool] / weights[pool].sum()
                liked.add(int(rng.choice(pool, p=p)))
            else:
                liked.add(int(rng.choice(everything, p=overall)))
        out.append(np.array(sorted(liked)))
    return out


def _interaction_matrix(likes: list[np.ndarray], items: int) -> sparse.csr_matrix:
    rows = np.concatenate([np.full(len(liked), user) for user, liked in enumerate(likes)])
    cols = np.concatenate(likes)
    return sparse.csr_matrix((np.ones(len(cols), np.float32), (rows, cols)), shape=(len(likes), items))


def _item_factors(matrix: sparse.csr_matrix, dimensions: int = 32) -> np.ndarray:
    dimensions = max(2, min(dimensions, min(matrix.shape) - 1))
    svd = TruncatedSVD(n_components=dimensions, random_state=SEED).fit(matrix)
    return normalize((svd.components_.T * svd.singular_values_).astype(np.float32))


# evaluate_recommenders
#
# Description: Hide some likes of each simulated reader and measure hit rate and
# recall at 10.
#
# Params:
# likes - Liked story rows of each simulated reader.
# tfidf - TF-IDF matrix, for the content-based method.
# counts - Same-event outlet counts, to break popularity ties.
# rng - Seeded random generator.
def evaluate_recommenders(
    likes: list[np.ndarray], tfidf: sparse.csr_matrix, counts: np.ndarray, rng: np.random.Generator,
) -> dict[str, Any]:
    """Hide 20% of each simulated reader's likes; can each method find them in its top 10?"""
    items = tfidf.shape[0]
    train, test = [], []
    for liked in likes:
        shuffled = rng.permutation(liked)
        held = max(1, len(shuffled) // 5)
        test.append(shuffled[:held])
        train.append(np.sort(shuffled[held:]))
    interactions = _interaction_matrix(train, items)
    item_users = normalize(interactions.T.tocsr())
    factors = _item_factors(interactions)
    liked_counts = np.asarray(interactions.sum(axis=0)).ravel()
    popular = liked_counts + 1e-3 * np.log1p(counts)

    def ranked(scores: np.ndarray, seen: np.ndarray) -> np.ndarray:
        scores = scores.astype(np.float64).copy()
        scores[seen] = -np.inf
        top = np.argpartition(-scores, TOP_N)[:TOP_N]
        return top

    def scaled(values: np.ndarray) -> np.ndarray:
        low, high = values.min(), values.max()
        return (values - low) / ((high - low) or 1.0)

    methods = {
        "Popularity": lambda seen: popular,
        "Content-based (TF-IDF)": lambda seen: np.asarray(
            tfidf @ normalize(np.asarray(tfidf[seen].mean(axis=0)).reshape(1, -1))[0]).ravel(),
        "Item-item collaborative": lambda seen: np.asarray(
            item_users @ np.asarray(item_users[seen].sum(axis=0)).ravel()).ravel(),
        "Matrix factorisation (SVD)": lambda seen: factors @ normalize(factors[seen].mean(axis=0, keepdims=True))[0],
    }
    users = rng.choice(len(likes), size=min(EVAL_READERS, len(likes)), replace=False)
    results = {name: {"hits": 0, "recall": 0.0} for name in [*methods, "Hybrid (content + factorisation)"]}
    for user in users:
        seen, hidden = train[user], set(test[user].tolist())
        if not len(seen):
            continue
        scores = {name: method(seen) for name, method in methods.items()}
        scores["Hybrid (content + factorisation)"] = (
            scaled(scores["Content-based (TF-IDF)"]) + scaled(scores["Matrix factorisation (SVD)"])
        )
        for name, values in scores.items():
            found = len(hidden & set(ranked(values, seen).tolist()))
            results[name]["hits"] += int(found > 0)
            results[name]["recall"] += found / len(hidden)
    evaluated = len(users)
    return {
        "readers": len(likes), "evaluated": evaluated, "top_n": TOP_N,
        "methods": [
            {"name": name, "hit_rate": round(value["hits"] / evaluated, 4),
             "recall": round(value["recall"] / evaluated, 4)}
            for name, value in results.items()
        ],
        "note": "Readers are simulated from topic interests, so collaborative scores reflect that design.",
    }


# keyword_baskets
#
# Description: Build one basket of characteristic words per article for rule mining.
#
# Params:
# matrix - TF-IDF matrix of every story.
# vocabulary - TF-IDF feature names.
# top - Words kept per article (default: 6).
def keyword_baskets(matrix: sparse.csr_matrix, vocabulary: np.ndarray, top: int = 6) -> list[frozenset[str]]:
    """Each article's most characteristic single words, skipping words in over 5% of articles."""
    share = np.asarray((matrix > 0).mean(axis=0)).ravel()
    usable = np.array([
        " " not in term and term.isalpha() and len(term) > 2 for term in vocabulary
    ]) & (share <= 0.05)
    baskets = []
    for i in range(matrix.shape[0]):
        start, end = matrix.indptr[i], matrix.indptr[i + 1]
        columns, values = matrix.indices[start:end], matrix.data[start:end]
        keep = usable[columns]
        columns, values = columns[keep], values[keep]
        chosen = columns[np.argsort(-values)[:top]]
        baskets.append(frozenset(str(vocabulary[j]) for j in chosen))
    return baskets


# mine_rules
#
# Description: Mine the baskets with Apriori and FP-Growth, check they agree, and keep
# the rules.
#
# Params:
# baskets - Keyword baskets, one per article.
def mine_rules(baskets: list[frozenset[str]]) -> dict[str, Any]:
    min_count = max(4, int(0.002 * len(baskets)))
    started = time.perf_counter()
    by_apriori = rules.apriori(baskets, min_count)
    apriori_seconds = time.perf_counter() - started
    started = time.perf_counter()
    by_fpgrowth = rules.fpgrowth(baskets, min_count)
    fpgrowth_seconds = time.perf_counter() - started
    if by_apriori != by_fpgrowth:
        raise ValueError("Apriori and FP-Growth disagree; the itemset miners are inconsistent")
    sizes = Counter(len(itemset) for itemset in by_apriori)
    return {
        "baskets": len(baskets), "min_count": min_count,
        "min_support": round(min_count / len(baskets), 5),
        "itemsets": {str(size): count for size, count in sorted(sizes.items())},
        "apriori_seconds": round(apriori_seconds, 3), "fpgrowth_seconds": round(fpgrowth_seconds, 3),
        "rules": rules.association_rules(by_apriori, len(baskets)),
        "basket_rule": "the 6 most characteristic words of each article (words in over 5% of articles skipped)",
    }


# thread_map
#
# Description: Project a sample of stories to 2-D with PCA and t-SNE for the thread
# map.
#
# Params:
# vectors - Unit-length autoencoder vectors of every story.
# train_mask - True for stories in the training split.
# assignments - Thread of each story.
# rows - Snapshot rows, for IDs and titles.
# categories - Classifier topics, or None.
def thread_map(
    vectors: np.ndarray, train_mask: np.ndarray, assignments: np.ndarray,
    rows: list[dict], categories: np.ndarray | None,
) -> dict[str, Any]:
    rng = np.random.default_rng(SEED)
    idx = _sample(len(vectors), MAP_POINTS, rng)
    sample = vectors[idx]
    started = time.perf_counter()
    flat = PCA(n_components=2, random_state=SEED).fit(sample)
    pca = flat.transform(sample)
    pca_seconds = time.perf_counter() - started
    started = time.perf_counter()
    perplexity = float(min(30, max(2, (len(idx) - 1) // 4)))
    tsne = TSNE(
        n_components=2, perplexity=perplexity, init="pca", learning_rate="auto", random_state=SEED,
    ).fit_transform(sample)
    tsne_seconds = time.perf_counter() - started

    def unit(values: np.ndarray) -> np.ndarray:
        low = values.min(axis=0)
        return (values - low) / np.where(np.ptp(values, axis=0) > 0, np.ptp(values, axis=0), 1.0)

    pca, tsne = unit(pca), unit(tsne)
    scree = PCA(n_components=min(20, vectors.shape[1]), random_state=SEED).fit(vectors[train_mask])
    points = [{
        "id": rows[int(i)]["id"], "title": rows[int(i)]["title"][:120], "thread": str(int(assignments[i])),
        "topic": "" if categories is None else str(categories[i]),
        "pca": [round(float(pca[j, 0]), 4), round(float(pca[j, 1]), 4)],
        "tsne": [round(float(tsne[j, 0]), 4), round(float(tsne[j, 1]), 4)],
    } for j, i in enumerate(idx)]
    return {
        "points": points, "pca_variance_2d": round(float(flat.explained_variance_ratio_.sum()), 4),
        "pca_cumulative": [round(float(value), 4) for value in np.cumsum(scree.explained_variance_ratio_)],
        "perplexity": perplexity, "pca_seconds": round(pca_seconds, 3), "tsne_seconds": round(tsne_seconds, 3),
    }


# build
#
# Description: Run every analysis on a trained snapshot and write its files.
#
# Params:
# directory - Path of a snapshot with baseline and neural files.
def build(directory: Path) -> tuple[dict[str, Any], list[str]]:
    """Run every analysis on a trained snapshot; write its files and return a summary."""
    rows = documents(directory)
    groups = read_json(directory / "groups.json")
    train_mask = np.load(directory / "train.npy", allow_pickle=False)
    vectors = np.load(directory / "neural.npy", allow_pickle=False)
    inputs = np.load(directory / "inputs.npy", allow_pickle=False)
    matrix = sparse.load_npz(directory / "tfidf.npz").tocsr()
    vocabulary = joblib.load(directory / "preprocessing.joblib")["tfidf"].get_feature_names_out()
    labels = [str(row.get("category") or "") for row in rows]
    categories = np.array(labels) if any(label not in UNLABELLED for label in labels) else None
    group_array = np.array(groups)
    rng = np.random.default_rng(SEED)
    started = time.perf_counter()

    with threadpool_limits(limits=4):
        k, k_sweep = choose_k(vectors[train_mask])
        clusters, assignments, topics = fit_threads(vectors, train_mask, k, matrix, vocabulary, rows)
        clustering = compare_clusterers(vectors, k, categories)
        clustering["threads_vs_topics"] = _agreement(assignments, categories)
        metric_spaces = {"SVD features (scaled)": inputs, "Autoencoder (unit length)": vectors}
        metrics = compare_metrics(metric_spaces, group_array, categories)
        counts = event_coverage(np.load(directory / "svd.npy", allow_pickle=False), rows)
        interests = np.array([
            label if label not in UNLABELLED else f"thread-{assignments[i]}" for i, label in enumerate(labels)
        ])
        likes = simulate_readers(interests, 1.0 + np.log1p(counts.astype(float)), rng)
        recommenders = evaluate_recommenders(likes, matrix, counts, rng)
        collab = _item_factors(_interaction_matrix(likes, len(rows)))
        association = mine_rules(keyword_baskets(matrix, vocabulary))
        layout = thread_map(vectors, train_mask, assignments, rows, categories)

    joblib.dump(clusters, directory / "clusters.joblib")
    np.save(directory / "assignments.npy", assignments, allow_pickle=False)
    write_json(directory / "topics.json", topics)
    np.save(directory / "collab.npy", collab, allow_pickle=False)
    np.save(directory / "popularity.npy", counts, allow_pickle=False)
    write_json(directory / "terms.json", [str(term) for term in vocabulary])
    write_json(directory / "map.json", layout)
    summary = {
        "k": k_sweep, "clustering": clustering, "metrics": metrics,
        "popularity": popularity(rows, groups, counts), "recommenders": recommenders,
        "rules": association,
        "map": {key: value for key, value in layout.items() if key != "points"},
        "topics_available": categories is not None,
        "seconds": round(time.perf_counter() - started, 2),
    }
    write_json(directory / "insights.json", summary)
    return summary, list(OUTPUTS)


# upgrade
#
# Description: Rerun the analysis on a snapshot that is already trained, without
# retraining the autoencoder, and refresh the artifact fingerprints it changes.
#
# Params:
# directory - Path of a trained snapshot.
def upgrade(directory: Path) -> dict[str, Any]:
    """
    Algorithm:
    1. Read the training record, then run every analysis.
    2. Fingerprint each file the analysis wrote and record the chosen k.
    """
    training = read_json(directory / "training.json")
    summary, outputs = build(directory)
    for name in outputs:
        training["artifacts"][name] = digest(directory / name)
    training["clusters"] = summary["k"]["chosen_k"]
    training["elbow_k"] = summary["k"]["elbow_k"]
    write_json(directory / "training.json", training)

    ### Returns the chosen k and how long the analysis took.
    return {"chosen_k": summary["k"]["chosen_k"], "elbow_k": summary["k"]["elbow_k"], "seconds": summary["seconds"]}
