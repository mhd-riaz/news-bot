"""AI-simulated recommender evaluation: rank, build a blind pool, then score.

Everything here is AI-simulated. Readers come from personas.json and grades come from an
AI judge (Copilot). Results are proxies, not real reader feedback.

    ml/.venv/bin/python -B submission/evidence/simulated/simulate_eval.py rank
    ml/.venv/bin/python -B submission/evidence/simulated/simulate_eval.py score
"""

from __future__ import annotations

import argparse
import hashlib
import json
import random
import re
import sys
from datetime import UTC, datetime
from itertools import combinations
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[2]
sys.path.insert(0, str(HERE.parent))
from verify_local import request  # noqa: E402  (reuses the proxy-free localhost client)

SNAPSHOT = "demo-20261210T074758Z"
DOCUMENTS = ROOT / "ml/artifacts/recommender" / SNAPSHOT / "documents.jsonl"
METHODS = ("tfidf", "svd", "neural")
K = 5
SEED = 20261210
LABEL = "ai-simulated"
MIN_SUPPORT = 0.10
MIN_CONFIDENCE = 0.5


def sha(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def documents() -> dict[str, dict]:
    with DOCUMENTS.open(encoding="utf-8") as handle:
        return {row["id"]: row for row in map(json.loads, handle)}


def pick_likes(persona: dict, docs: dict[str, dict]) -> list[str]:
    pattern = re.compile(r"\b(" + "|".join(map(re.escape, persona["keywords"])) + r")\b", re.IGNORECASE)
    matches = [doc for doc in docs.values() if pattern.search(doc["title"])]
    matches.sort(key=lambda doc: (doc["published_at"], doc["id"]), reverse=True)
    if len(matches) < 3:
        raise ValueError(f"{persona['id']} has fewer than 3 matching snapshot articles")
    return [doc["id"] for doc in matches[:3]]


def recommend(liked: list[str], method: str) -> list[dict]:
    payload = {"liked": liked, "disliked": [], "viewed": [], "method": method, "limit": K, "window": "fresh"}
    status, data = request("/api/v1/recommendations", payload)
    if status != 200 or data["snapshot_id"] != SNAPSHOT or len(data["items"]) != K:
        raise RuntimeError(f"recommendation failed for {method}: HTTP {status}")
    return [{key: item.get(key) for key in ("id", "group", "topic", "reason")} for item in data["items"]]


def rank() -> None:
    personas_path = HERE / "personas.json"
    personas = json.loads(personas_path.read_text(encoding="utf-8"))["personas"]
    docs = documents()
    cold = {method: recommend([], method) for method in METHODS}
    cold_ids = [item["id"] for item in cold["tfidf"]]
    cold_same_for_all_methods = all([item["id"] for item in cold[m]] == cold_ids for m in METHODS)
    readers, lines = [], ["# Blind grading pool (AI-simulated)", "",
                          "Method names are hidden and order is shuffled. Grade 2/1/0 against the interest.", ""]
    for persona in personas:
        liked = pick_likes(persona, docs)
        rankings = {method: recommend(liked, method) for method in METHODS}
        rankings["cold_start"] = cold["tfidf"]
        pool = sorted({item["id"] for items in rankings.values() for item in items})
        random.Random(f"{SEED}-{persona['id']}").shuffle(pool)
        readers.append({**persona, "liked": liked, "liked_titles": [docs[i]["title"] for i in liked],
                        "rankings": rankings, "blind_pool": pool})
        lines += [f"## {persona['id']} - {persona['interest']}", ""]
        lines += [f"- liked: {docs[i]['title']}" for i in liked]
        lines.append("")
        for number, article_id in enumerate(pool, 1):
            doc = docs[article_id]
            snippet = " ".join(doc["display_text"].split())[:160]
            lines.append(f"{number}. `{article_id}` {doc['title']} — {snippet}")
        lines.append("")
    record = {
        "label": LABEL, "at": datetime.now(UTC).isoformat(), "snapshot_id": SNAPSHOT, "k": K, "window": "fresh",
        "personas_sha256": sha(personas_path), "documents_sha256": sha(DOCUMENTS), "seed": SEED,
        "cold_start_same_for_all_methods": cold_same_for_all_methods, "readers": readers,
    }
    (HERE / "rankings.json").write_text(json.dumps(record, indent=2) + "\n", encoding="utf-8")
    (HERE / "blind-pool.md").write_text("\n".join(lines), encoding="utf-8")
    print(json.dumps({"readers": len(readers), "pooled_pairs": sum(len(r["blind_pool"]) for r in readers),
                      "cold_start_same_for_all_methods": cold_same_for_all_methods}))


def precision(grades: list[int]) -> float:
    return sum(grade == 2 for grade in grades) / K


def ndcg(grades: list[int], pool: list[int]) -> float:
    def dcg(values: list[int]) -> float:
        return sum((2 ** grade - 1) / __import__("math").log2(rank + 2) for rank, grade in enumerate(values))
    ideal = dcg(sorted(pool, reverse=True)[:K])
    return dcg(grades) / ideal if ideal else 0.0


def bootstrap(values: list[float], seed: int) -> list[float]:
    rng = random.Random(seed)
    means = sorted(sum(rng.choices(values, k=len(values))) / len(values) for _ in range(10_000))
    return [round(means[249], 4), round(means[9_749], 4)]


def rules(baskets: list[set[str]]) -> dict:
    n = len(baskets)
    count = lambda items: sum(set(items) <= basket for basket in baskets)
    singles = {item: count([item]) for item in sorted(set().union(*baskets))}
    found = []
    for a, b in combinations(sorted(singles), 2):
        both = count([a, b])
        if both / n < MIN_SUPPORT:
            continue
        for left, right in ((a, b), (b, a)):
            confidence = both / singles[left]
            lift = confidence / (singles[right] / n)
            found.append({"if": left, "then": right, "support": round(both / n, 4),
                          "confidence": round(confidence, 4), "lift": round(lift, 4),
                          "baskets_with_both": both,
                          "kept": confidence >= MIN_CONFIDENCE and lift > 1})
    found.sort(key=lambda rule: (-rule["lift"], -rule["support"], rule["if"], rule["then"]))
    return {"baskets": n, "item_support": {item: round(c / n, 4) for item, c in singles.items()},
            "min_support": MIN_SUPPORT, "min_confidence": MIN_CONFIDENCE, "min_lift_exclusive": 1.0,
            "pairs_meeting_support": len(found) // 2, "kept_rules": [r for r in found if r["kept"]],
            "all_rules_meeting_support": found}


def score() -> None:
    record = json.loads((HERE / "rankings.json").read_text(encoding="utf-8"))
    grade_path = HERE / "grades.jsonl"
    rows = [json.loads(line) for line in grade_path.read_text(encoding="utf-8").splitlines() if line.strip()]
    grades: dict[str, dict[str, int]] = {}
    for row in rows:
        if row["label_source"] != LABEL or row["grade"] not in (0, 1, 2):
            raise ValueError("every grade must be ai-simulated and 0, 1 or 2")
        if row["article_id"] in grades.setdefault(row["persona"], {}):
            raise ValueError("duplicate grade")
        grades[row["persona"]][row["article_id"]] = row["grade"]
    arms = (*METHODS, "cold_start")
    per_reader: dict[str, dict] = {arm: {} for arm in arms}
    baskets = []
    for reader in record["readers"]:
        pool = grades.get(reader["id"], {})
        if set(pool) != set(reader["blind_pool"]):
            raise ValueError(f"grades for {reader['id']} do not match its blind pool")
        for arm in arms:
            top = [pool[item["id"]] for item in reader["rankings"][arm]]
            per_reader[arm][reader["id"]] = {"precision_at_5": precision(top),
                                             "pooled_ndcg_at_5": round(ndcg(top, list(pool.values())), 4)}
        groups = {item["group"] for items in reader["rankings"].values() for item in items
                  if item.get("group") and pool[item["id"]] == 2}
        if groups:
            baskets.append(groups)
    summary = {}
    for offset, arm in enumerate(arms):
        p = [v["precision_at_5"] for v in per_reader[arm].values()]
        g = [v["pooled_ndcg_at_5"] for v in per_reader[arm].values()]
        summary[arm] = {"precision_at_5": round(sum(p) / len(p), 4), "precision_at_5_ci95": bootstrap(p, SEED + offset),
                        "pooled_ndcg_at_5": round(sum(g) / len(g), 4), "pooled_ndcg_at_5_ci95": bootstrap(g, SEED + 10 + offset),
                        "readers": len(p)}
    paired = {}
    for a, b in combinations(METHODS, 2):
        diffs = [per_reader[a][r]["pooled_ndcg_at_5"] - per_reader[b][r]["pooled_ndcg_at_5"] for r in per_reader[a]]
        paired[f"{a}_minus_{b}_ndcg"] = {"mean": round(sum(diffs) / len(diffs), 4), "ci95": bootstrap(diffs, SEED + 99),
                                         "wins": sum(d > 0 for d in diffs), "ties": sum(d == 0 for d in diffs),
                                         "losses": sum(d < 0 for d in diffs)}
    result = {
        "label": LABEL, "warning": "AI-simulated readers and AI grades. Not real reader feedback.",
        "at": datetime.now(UTC).isoformat(), "snapshot_id": record["snapshot_id"], "k": K,
        "readers": len(record["readers"]), "graded_pairs": len(rows),
        "rankings_sha256": sha(HERE / "rankings.json"), "grades_sha256": sha(grade_path),
        "summary": summary, "paired_ndcg_differences": paired, "per_reader": per_reader,
        "association_rules": {"basket": "Unsupervised story groups of the articles graded 2 for one simulated reader",
                              **rules(baskets)},
    }
    (HERE / "results.json").write_text(json.dumps(result, indent=2) + "\n", encoding="utf-8")
    print(json.dumps({"summary": summary, "paired": paired,
                      "kept_rules": result["association_rules"]["kept_rules"],
                      "baskets": result["association_rules"]["baskets"]}, indent=2))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("step", choices=("rank", "score"))
    {"rank": rank, "score": score}[parser.parse_args().step]()
