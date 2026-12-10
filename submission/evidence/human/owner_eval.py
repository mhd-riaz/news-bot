"""Owner review: one real reader picks liked stories, then grades blind top-5 lists.

This is human evidence from one team member (Mohamed Riaz). It is a single-reader check,
not a general result. Keep it separate from the AI-simulated study in ../simulated/.

    ml/.venv/bin/python -B submission/evidence/human/owner_eval.py candidates
    ml/.venv/bin/python -B submission/evidence/human/owner_eval.py rank
    ml/.venv/bin/python -B submission/evidence/human/owner_eval.py score
"""

from __future__ import annotations

import argparse
import json
import random
import re
import sys
from datetime import UTC, datetime
from itertools import combinations
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent / "simulated"))
import simulate_eval as sim  # noqa: E402  (shared ranking client, metrics and rule mining)

LABEL = "human-owner"
GRADER = "Mohamed Riaz"
SEED = 20261211
CANDIDATES_PER_INTEREST = 8
FRESH_START = "2026-11-10T07:47:58"  # snapshot time minus 30 days, the reader's fresh window
INTERESTS = {
    "technology": (r"\b(technology|tech|software|smartphone|semiconductor|chipmaker|cyber\w*|data cent(?:re|er)s?)\b", re.I),
    "ai": (r"\b(AI|artificial intelligence|OpenAI|ChatGPT|Anthropic|Gemini|chatbots?|LLMs?)\b", 0),
    "politics": (r"\b(election\w*|parliament|Lok Sabha|Rajya Sabha|politic\w*|BJP|Congress|senate|cabinet)\b", re.I),
    "quantum computing": (r"\bquantum\b", re.I),
    "machine learning": (r"\b(machine learning|deep learning|neural networks?|data scien\w+)\b", re.I),
}


def candidates() -> None:
    docs = sim.documents()
    out = {}
    for interest, (pattern, flags) in INTERESTS.items():
        regex = re.compile(pattern, flags)
        field = "display_text" if interest == "machine learning" else "title"
        matches = [d for d in docs.values()
                   if d["published_at"] >= FRESH_START and d.get("date_verified") and regex.search(d[field] or "")]
        matches.sort(key=lambda d: (d["published_at"], d["id"]), reverse=True)
        picked, seen = [], set()
        for doc in matches:
            key = re.sub(r"\W+", " ", doc["title"].lower())[:45]
            if key not in seen:
                seen.add(key)
                picked.append({name: doc[name] for name in ("id", "title", "source_name", "published_at")})
            if len(picked) == CANDIDATES_PER_INTEREST:
                break
        out[interest] = {"rule": f"{field} matches {pattern}", "fresh_matches": len(matches), "candidates": picked}
    record = {"label": LABEL, "at": datetime.now(UTC).isoformat(), "snapshot_id": sim.SNAPSHOT,
              "documents_sha256": sim.sha(sim.DOCUMENTS), "fresh_start": FRESH_START, "interests": out}
    (HERE / "candidates.json").write_text(json.dumps(record, indent=2) + "\n", encoding="utf-8")
    print(json.dumps({k: v["fresh_matches"] for k, v in out.items()}))


def rank() -> None:
    likes_path = HERE / "owner-likes.json"
    likes = json.loads(likes_path.read_text(encoding="utf-8"))
    if likes["label_source"] != LABEL:
        raise ValueError("owner-likes.json must be human-owner input")
    docs = sim.documents()
    cold = sim.recommend([], "tfidf")
    profiles, lines = [], ["# Blind grading pool (owner review)", "",
                           "Method names are hidden and order is shuffled. Grade 2/1/0 against the interest.", ""]
    for interest, liked in likes["interests"].items():
        if not liked:
            continue
        if any(article_id not in docs for article_id in liked):
            raise ValueError(f"{interest}: a liked ID is not in the snapshot")
        rankings = {method: sim.recommend(liked, method) for method in sim.METHODS}
        rankings["cold_start"] = cold
        pool = sorted({item["id"] for items in rankings.values() for item in items})
        random.Random(f"{SEED}-{interest}").shuffle(pool)
        profiles.append({"interest": interest, "liked": liked, "liked_titles": [docs[i]["title"] for i in liked],
                         "rankings": rankings, "blind_pool": pool})
        lines += [f"## {interest}", ""] + [f"- liked: {docs[i]['title']}" for i in liked] + [""]
        lines += [f"{n}. `{i}` {docs[i]['title']} ({docs[i]['source_name']})" for n, i in enumerate(pool, 1)] + [""]
    record = {"label": LABEL, "at": datetime.now(UTC).isoformat(), "snapshot_id": sim.SNAPSHOT, "k": sim.K,
              "window": "fresh", "likes_sha256": sim.sha(likes_path), "documents_sha256": sim.sha(sim.DOCUMENTS),
              "seed": SEED, "profiles": profiles}
    (HERE / "rankings.json").write_text(json.dumps(record, indent=2) + "\n", encoding="utf-8")
    (HERE / "blind-pool.md").write_text("\n".join(lines), encoding="utf-8")
    print(json.dumps({"profiles": len(profiles), "pooled_pairs": sum(len(p["blind_pool"]) for p in profiles)}))


def score() -> None:
    record = json.loads((HERE / "rankings.json").read_text(encoding="utf-8"))
    grade_path = HERE / "grades.jsonl"
    rows = [json.loads(line) for line in grade_path.read_text(encoding="utf-8").splitlines() if line.strip()]
    grades: dict[str, dict[str, int]] = {}
    for row in rows:
        if row["label_source"] != LABEL or row["grader"] != GRADER or row["grade"] not in (0, 1, 2):
            raise ValueError("every grade must be a human-owner grade of 0, 1 or 2")
        if row["article_id"] in grades.setdefault(row["interest"], {}):
            raise ValueError("duplicate grade")
        grades[row["interest"]][row["article_id"]] = row["grade"]
    arms = (*sim.METHODS, "cold_start")
    per_profile: dict[str, dict] = {arm: {} for arm in arms}
    baskets = []
    for profile in record["profiles"]:
        pool = grades.get(profile["interest"], {})
        if set(pool) != set(profile["blind_pool"]):
            raise ValueError(f"grades for {profile['interest']} do not match its blind pool")
        for arm in arms:
            top = [pool[item["id"]] for item in profile["rankings"][arm]]
            per_profile[arm][profile["interest"]] = {
                "precision_at_5": sim.precision(top), "pooled_ndcg_at_5": round(sim.ndcg(top, list(pool.values())), 4)}
        groups = {item["group"] for items in profile["rankings"].values() for item in items
                  if item.get("group") and pool[item["id"]] == 2}
        if groups:
            baskets.append(groups)
    summary = {}
    for arm in arms:
        p = [v["precision_at_5"] for v in per_profile[arm].values()]
        g = [v["pooled_ndcg_at_5"] for v in per_profile[arm].values()]
        summary[arm] = {"precision_at_5": round(sum(p) / len(p), 4), "pooled_ndcg_at_5": round(sum(g) / len(g), 4),
                        "profiles": len(p)}
    paired = {}
    for a, b in combinations(sim.METHODS, 2):
        diffs = [per_profile[a][k]["pooled_ndcg_at_5"] - per_profile[b][k]["pooled_ndcg_at_5"] for k in per_profile[a]]
        paired[f"{a}_minus_{b}_ndcg"] = {"mean": round(sum(diffs) / len(diffs), 4), "wins": sum(d > 0 for d in diffs),
                                         "ties": sum(d == 0 for d in diffs), "losses": sum(d < 0 for d in diffs)}
    result = {
        "label": LABEL, "grader": GRADER,
        "warning": "One team member graded these lists. A single-reader check, not a general result.",
        "at": datetime.now(UTC).isoformat(), "snapshot_id": record["snapshot_id"], "k": record["k"],
        "profiles": len(record["profiles"]), "graded_pairs": len(rows),
        "rankings_sha256": sim.sha(HERE / "rankings.json"), "grades_sha256": sim.sha(grade_path),
        "summary": summary, "paired_ndcg_differences": paired, "per_profile": per_profile,
        "association_rules": {"basket": "Unsupervised story groups of the articles the owner graded 2 for one interest",
                              **sim.rules(baskets)},
    }
    (HERE / "results.json").write_text(json.dumps(result, indent=2) + "\n", encoding="utf-8")
    print(json.dumps({"summary": summary, "paired": paired, "baskets": result["association_rules"]["baskets"],
                      "kept_rules": result["association_rules"]["kept_rules"]}, indent=2))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("step", choices=("candidates", "rank", "score"))
    {"candidates": candidates, "rank": rank, "score": score}[parser.parse_args().step]()
