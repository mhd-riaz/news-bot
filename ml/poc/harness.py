"""Read-only POC harness. Run from ml/: ``uv run --no-sync python poc/harness.py <command> <snapshot>``.

Only ``coverage`` and ``freeze-inputs`` read the news database, and only with find().
Private outputs must go under ml/artifacts/, which git ignores.
"""

from __future__ import annotations

import argparse
import itertools
import json
import platform
import random
import subprocess
import time
from collections import Counter, defaultdict
from datetime import date, datetime, timedelta
from importlib.metadata import version
from pathlib import Path
from zoneinfo import ZoneInfo

import numpy as np
from pymongo import MongoClient
from scipy import sparse
from sklearn.cluster import MiniBatchKMeans
from sklearn.feature_extraction.text import TfidfVectorizer
from sklearn.metrics import adjusted_rand_score
from threadpoolctl import threadpool_limits

from newsmlv2.admit import Admitted, Policy, judge
from newsmlv2.clean import clean_article
from newsmlv2.load import _to_article
from newsrec.data import (
    ROOT, SEED, digest, documents, english_text, input_text, read_json, settings, write_json,
)
from newsrec.index import Index
from newsrec.model import story_groups

LABELS = ROOT.parents[2] / "data" / "labels" / "labels.jsonl"
INDIA = ZoneInfo("Asia/Kolkata")
GAP_HOURS = 2  # C15 alerts when no new articles arrive for 2 h.
TRIAL_C_DAYS = 10
ARTIFACTS = ROOT.parent  # ml/artifacts/, which git ignores
HARNESS = Path(__file__).resolve()
CODE_PATHS = ("ml/poc", "ml/src", "ml/pyproject.toml", "ml/uv.lock")
LIBRARIES = ("numpy", "scipy", "scikit-learn", "pymongo")
CLASSIFIER_LIBRARIES = (*LIBRARIES, "sentence-transformers", "transformers", "torch")
BATCH = 50  # stories per classifier call, as in the 7 Dec batch check
# The fields, text clips and admission rules newsrec.data.freeze uses; the replay must match it.
PROJECTION = {
    **{name: 1 for name in (
        "_id", "source_id", "source_name", "url", "normalized_url", "canonical_url",
        "title", "image_url", "content_hash", "language", "country",
        "published_at", "collected_at", "scrape_status", "published_at_source", "date_verified",
    )},
    "summary": {"$substrCP": [{"$ifNull": ["$summary", ""]}, 0, 3000]},
    "content": {"$substrCP": [{"$ifNull": ["$content", ""]}, 0, 12_000]},
}
POLICY = Policy(
    min_words=0, min_title_words=3, max_age_days=365 * 30,
    reject_exact_duplicates=False, reject_non_latin=True,
)


def _git(*args: str) -> str | None:
    try:
        return subprocess.run(
            ["git", *args], cwd=HARNESS.parents[2], capture_output=True,
            text=True, check=True, timeout=60,
        ).stdout.strip()
    except (OSError, subprocess.SubprocessError):
        return None


def _code_state() -> dict:
    changes = _git("status", "--porcelain", "--", *CODE_PATHS)
    return {
        "commit": _git("rev-parse", "HEAD"),
        "code_changed_since_commit": None if changes is None else bool(changes),
        "harness_sha256": digest(HARNESS),
    }


# Taken once when the harness starts, so an edit during a long run cannot change the record.
STARTUP = _code_state()


def provenance(*packages: str) -> dict:
    """The code state at startup and the library versions behind a private result."""
    return {**STARTUP, "python": platform.python_version(),
            **{package: version(package) for package in packages}}


def read_labels(path: Path = LABELS) -> list[dict]:
    rows = [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]
    unknown = {row["split"] for row in rows} - {"train", "test"}
    if unknown:
        raise ValueError(f"unknown label split: {sorted(unknown)}")
    return rows


def identities(row: dict) -> set[str]:
    """A label's article ID and its aliases (older IDs of the same article)."""
    return {row["article_id"], *row.get("aliases", [])}


def label_inventory(directory: Path, label_path: Path = LABELS) -> dict:
    ids = {row["id"] for row in documents(directory)}
    label_rows = read_labels(label_path)
    test_ids = {value for row in label_rows if row["split"] == "test" for value in identities(row)}
    train_rows = [row for row in label_rows if row["split"] == "train"]
    if any(identities(row) & test_ids for row in train_rows):
        raise ValueError("a training record overlaps a protected test identity")
    matched_train = [row for row in train_rows if identities(row) & ids]
    training_ids = sorted(ids & {value for row in matched_train for value in identities(row)})
    if set(training_ids) & test_ids:
        raise ValueError("protected test article entered the training-only list")
    return {
        "main_id_train": sum(row["article_id"] in ids for row in train_rows),
        "main_id_test": sum(row["article_id"] in ids for row in label_rows if row["split"] == "test"),
        "matched_train_records": len(matched_train),
        "matched_train_ids": len(training_ids), "protected_test_ids": len(test_ids & ids),
        "all_protected_test_ids": len(test_ids),
        "labels_sha256": digest(label_path),
        "training_ids": training_ids,
    }


def max_gaps(start: datetime, cut: datetime, times: list[datetime]) -> dict[str, float]:
    """Longest wait between collections, in hours, for each India day whose edition fits the window."""
    times = sorted(times)
    gaps = {}
    day = start.astimezone(INDIA).date()
    while True:
        opens = datetime(day.year, day.month, day.day, tzinfo=INDIA)
        closes = opens + timedelta(days=1, hours=6)  # C9: day D's edition opens at D+1 06:00.
        if closes > cut:
            return gaps
        if opens >= start:
            edges = [opens, *(moment for moment in times if opens <= moment < closes), closes]
            gaps[day.isoformat()] = max(
                (later - earlier).total_seconds() for earlier, later in zip(edges, edges[1:])
            ) / 3600
        day += timedelta(days=1)


def coverage(directory: Path) -> dict:
    """Replay the recent window's admission read-only; any mismatch with the snapshot proves nothing."""
    manifest = read_json(directory / "manifest.json")
    cut = datetime.fromisoformat(manifest["collected_before"])
    start = cut - timedelta(days=manifest["recent_days"])
    rules = {
        publisher: frozenset(lines)
        for publisher, lines in read_json(directory / "boilerplate.json").items()
    }
    qualified: Counter[str] = Counter()
    rejected: defaultdict[str, Counter[str]] = defaultdict(Counter)
    times: list[datetime] = []
    passed: set[str] = set()
    uri, name = settings()
    with MongoClient(uri, tz_aware=True, serverSelectionTimeoutMS=10_000) as client:
        cursor = client[name].articles.find({"collected_at": {"$gte": start, "$lt": cut}}, PROJECTION)
        for document in cursor.batch_size(512):
            article = _to_article(document)
            day = article.collected_at.astimezone(INDIA).date().isoformat()
            qualified[day] += 1
            times.append(article.collected_at)
            title, summary, body = clean_article(
                article.title, article.summary, article.body,
                boilerplate=rules.get(article.publisher),
            )
            reason = judge(Admitted(article, title, summary, body), policy=POLICY, now=cut)
            if reason is not None:
                rejected[day][str(reason.reason)] += 1
            elif not english_text(input_text(title.text, summary.text, body.text)[0])[0]:
                rejected[day]["not_english_or_uncertain"] += 1
            else:
                passed.add(article.id)

    rows = documents(directory)
    recent = {
        row["id"]: row for row in rows if start <= datetime.fromisoformat(row["collected_at"]) < cut
    }
    kept = Counter(
        datetime.fromisoformat(row["collected_at"]).astimezone(INDIA).date().isoformat()
        for row in recent.values()
    )
    stories: Counter[str] = Counter()
    for row in rows:
        if not (row.get("date_verified") and row.get("published_at")):
            continue
        day = datetime.fromisoformat(row["published_at"]).astimezone(INDIA).date()
        closes = datetime(day.year, day.month, day.day, tzinfo=INDIA) + timedelta(days=1, hours=6)
        if datetime.fromisoformat(row["collected_at"]) < closes:
            stories[day.isoformat()] += 1
    matches = passed == set(recent)
    editions = {
        day: {"max_gap_hours": round(gap, 2), "stories": stories[day],
              "complete": matches and gap < GAP_HOURS and stories[day] > 0}
        for day, gap in max_gaps(start, cut, times).items()
    }
    complete = {day for day, info in editions.items() if info["complete"]}
    return {
        "cut": cut.isoformat(), "window_start": start.isoformat(),
        "boilerplate_sha256": digest(directory / "boilerplate.json"),
        "window_articles": sum(qualified.values()), "recent_kept": len(recent),
        "replay_matches_snapshot": matches,
        "missing_from_snapshot": len(passed - set(recent)),
        "unexpected_in_snapshot": len(set(recent) - passed),
        "collection_days": {
            day: {"qualified": qualified[day], "kept": kept[day],
                  "rejected": dict(sorted(rejected[day].items()))}
            for day in sorted(qualified)
        },
        "edition_days": editions, "gap_rule_hours": GAP_HOURS,
        "complete_days": len(complete),
        "followup_seed_days": sorted(
            day for day in complete
            if all((date.fromisoformat(day) + timedelta(days=offset)).isoformat() in complete
                   for offset in range(1, 8))
        ),
        "coverage_proven": matches and len(complete) >= TRIAL_C_DAYS,
    }


def grouping_matrix(rows: list[dict]) -> sparse.csr_matrix:
    """The temporary text vectors `newsrec.model.baseline` builds to find story groups."""
    with threadpool_limits(limits=4):
        return TfidfVectorizer(
            max_features=20_000, min_df=2, max_df=0.8, stop_words="english",
            sublinear_tf=True, dtype=np.float32,
        ).fit_transform([row["text"] for row in rows]).tocsr()


def grouping_baseline(directory: Path) -> dict:
    rows = documents(directory)
    started = time.perf_counter()
    matrix = grouping_matrix(rows)
    with threadpool_limits(limits=4):
        groups = story_groups(rows, matrix)
    elapsed = time.perf_counter() - started
    saved = read_json(directory / "groups.json")
    return {"seconds": elapsed, "identical_groups": groups == saved,
            "articles": len(rows), "groups": len(set(groups)), "threads": 4}


def seed_baseline(directory: Path) -> dict:
    """Five-seed agreement in float64, as the 7 Dec check ran, and in float32, as production
    runs; and whether production's own seed rebuilds the saved assignments."""
    vectors = np.load(directory / "neural.npy", allow_pickle=False)
    train = np.load(directory / "train.npy", allow_pickle=False)
    seeds = [SEED + offset for offset in range(5)]
    result: dict = {"seeds": seeds, "train_articles": int(train.sum()), "threads": 4}
    with threadpool_limits(limits=4):
        for name, data in (("float64", vectors.astype(np.float64)), ("float32", vectors.astype(np.float32))):
            assignments = [MiniBatchKMeans(
                n_clusters=8, random_state=seed, n_init=5, batch_size=512
            ).fit(data[train]).predict(data) for seed in seeds]
            result[f"ari_{name}"] = float(np.mean([
                adjusted_rand_score(left, right)
                for left, right in itertools.combinations(assignments, 2)
            ]))
            if name == "float32":
                saved = np.load(directory / "assignments.npy", allow_pickle=False)
                result["reproduces_saved_assignments"] = bool(np.array_equal(assignments[0], saved))
    return result


def rank_cases(directory: Path, output: Path, cases: list[dict], *, now: datetime,
               excluded_ids: set[str] | None = None,
               aliases: dict[str, set[str]] | None = None) -> dict:
    if output.exists():
        raise FileExistsError(output)
    index = Index(directory, clock=lambda: now)
    excluded = set(excluded_ids or ()) & set(index.positions)
    if len(excluded) > 2000:
        raise ValueError("protected IDs exceed the request's viewed-ID limit")
    protected_groups = {index.groups[index.positions[article_id]] for article_id in excluded}
    aliases = aliases or {}
    rng = random.Random(20261207)
    rankings = []
    blind = []
    shown = set()
    groups = set()
    for case in cases:
        if case["seed_id"] in excluded:
            raise ValueError("a protected test ID cannot be a POC seed")
        if index.groups[index.positions[case["seed_id"]]] in protected_groups:
            raise ValueError("a POC seed cannot share a story group with a protected test ID")
        request = {"seed_id": case["seed_id"], "viewed": sorted(excluded), "limit": 5}
        results = {method: index.recommend({**request, "method": method})["items"]
                   for method in ("neural", "tfidf")}
        pooled = sorted({item["id"] for items in results.values() for item in items})
        if set(pooled) & excluded:
            raise ValueError("protected test ID entered the blind pool")
        rng.shuffle(pooled)
        shown.update(pooled)
        shown.add(case["seed_id"])
        groups.update(index.groups[index.positions[article_id]] for article_id in (*pooled, case["seed_id"]))
        rankings.append({"case_id": case["seed_id"], "methods": {
            method: [item["id"] for item in items] for method, items in results.items()
        }})
        blind.append({"case_id": case["seed_id"], "items": [
            {"id": article_id, "title": index.rows[index.positions[article_id]]["title"]}
            for article_id in pooled
        ]})
    output.mkdir(parents=True)
    write_json(output / "rankings.json", rankings)
    write_json(output / "blind.json", blind)
    write_json(output / "shown.json", {
        "ids": sorted(shown),
        "aliases": sorted({alias for article_id in shown for alias in aliases.get(article_id, ())} - shown),
        "groups": sorted(groups),
    })
    hashes = {name: digest(output / name) for name in ("rankings.json", "blind.json", "shown.json")}
    result = {"seed": 20261207, "snapshot_sha256": digest(directory / "documents.jsonl"),
              "now": now.isoformat(), "cases": len(cases), "shown_stories": len(shown),
              "protected_ids_excluded": len(excluded),
              "hashes": hashes, **provenance(*LIBRARIES)}
    write_json(output / "result.json", result)
    return result


def first_training_seed(directory: Path, allowed: set[str], protected: set[str]) -> str | None:
    """The first training-only story whose story group holds no protected test ID."""
    rows = documents(directory)
    groups = read_json(directory / "groups.json")
    blocked = {group for row, group in zip(rows, groups, strict=True) if row["id"] in protected}
    return next((row["id"] for row, group in zip(rows, groups, strict=True)
                 if row["id"] in allowed and group not in blocked), None)


def freeze_inputs(directory: Path, output: Path) -> dict:
    """Copy once the raw fields the collector sends to the classifier, and the topic it stored.

    The copy holds article text, so it stays private; classify then runs from it alone.
    """
    if output.exists():
        raise FileExistsError(output)
    ids = [row["id"] for row in documents(directory)]
    fields = ("title", "summary", "content")
    stored = ("topic", "confidence", "model_version")
    rows = []
    uri, name = settings()
    with MongoClient(uri, serverSelectionTimeoutMS=10_000) as client:
        articles = client[name].articles
        for offset in range(0, len(ids), 500):
            chunk = ids[offset:offset + 500]
            found = {document["_id"]: document for document in articles.find(
                {"_id": {"$in": chunk}}, {key: 1 for key in (*fields, *stored)}
            )}
            if set(found) != set(chunk):
                raise ValueError("a snapshot article is missing from the database")
            rows.extend({
                "id": article_id,
                **{key: found[article_id].get(key) or "" for key in fields},
                "stored": {key: found[article_id].get(key) for key in stored},
            } for article_id in chunk)
    output.mkdir(parents=True)
    path = output / "inputs.jsonl"
    with path.open("w", encoding="utf-8") as stream:
        for row in rows:
            stream.write(json.dumps(row, ensure_ascii=True) + "\n")
    result = {"articles": len(rows), "snapshot_sha256": digest(directory / "documents.jsonl"),
              "inputs_sha256": digest(path), **provenance(*LIBRARIES)}
    write_json(output / "result.json", result)
    return result


def classify_snapshot(directory: Path, inputs: Path, output: Path, bundle: Path) -> dict:
    """Topic every snapshot story offline from the frozen inputs, as the classifier service does,
    and compare with the topics stored by the same model version."""
    if output.exists():
        raise FileExistsError(output)
    from newsmlv2.serve import load
    from newsmlv4.serving import SidecarModel

    with (inputs / "inputs.jsonl").open(encoding="utf-8") as stream:
        rows = [json.loads(line) for line in stream]
    if [row["id"] for row in rows] != [row["id"] for row in documents(directory)]:
        raise ValueError("the frozen inputs do not match the snapshot's stories")
    classifier = SidecarModel(load(bundle))
    model_version = classifier.metadata.get("snapshot_id") or classifier.metadata.get("model_version")
    topics = []
    started = time.perf_counter()
    for offset in range(0, len(rows), BATCH):
        chunk = rows[offset:offset + BATCH]
        labels, scores, _ = classifier.route([
            classifier.input_text(row["title"], row["summary"], row["content"]) for row in chunk
        ])
        topics.extend({"id": row["id"], "topic": str(label), "score": float(score)}
                      for row, label, score in zip(chunk, labels, scores, strict=True))
    seconds = time.perf_counter() - started
    same = [(row["stored"], item) for row, item in zip(rows, topics, strict=True)
            if row["stored"]["model_version"] == model_version and row["stored"]["topic"]]
    output.mkdir(parents=True)
    write_json(output / "topics.json", topics)
    result = {
        "articles": len(topics), "seconds": round(seconds, 2), "batch": BATCH,
        "model_version": model_version,
        "topics": dict(sorted(Counter(item["topic"] for item in topics).items())),
        "stored_model_versions": dict(sorted(
            Counter(str(row["stored"]["model_version"]) for row in rows).items()
        )),
        "stored_same_model": len(same),
        "stored_topic_agreement": sum(stored["topic"] == item["topic"] for stored, item in same),
        "stored_largest_confidence_gap": max((
            abs(float(stored["confidence"]) - item["score"])
            for stored, item in same if stored["confidence"] is not None
        ), default=None),
        "snapshot_sha256": digest(directory / "documents.jsonl"),
        "inputs_sha256": digest(inputs / "inputs.jsonl"),
        "bundle_sha256": digest(bundle / "bundle.joblib"),
        "topics_sha256": digest(output / "topics.json"),
        **provenance(*CLASSIFIER_LIBRARIES),
    }
    write_json(output / "result.json", result)
    return result


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command", choices=(
        "inventory", "coverage", "groups", "seeds", "rank", "freeze-inputs", "classify",
    ))
    parser.add_argument("snapshot", type=Path)
    parser.add_argument("--output", type=Path)
    parser.add_argument("--other", type=Path)
    parser.add_argument("--inputs", type=Path)
    parser.add_argument("--bundle", type=Path)
    parser.add_argument("--now", type=datetime.fromisoformat)
    args = parser.parse_args()
    if args.output is not None and not args.output.resolve().is_relative_to(ARTIFACTS.resolve()):
        parser.error(f"--output must be inside {ARTIFACTS}, which git ignores")
    libraries = LIBRARIES
    if args.command == "inventory":
        inventory = label_inventory(args.snapshot)
        if args.output is not None:
            if args.output.exists():
                raise FileExistsError(args.output)
            args.output.mkdir(parents=True)
            write_json(args.output / "train_ids.json", inventory.pop("training_ids"))
            inventory["train_ids_sha256"] = digest(args.output / "train_ids.json")
        else:
            inventory.pop("training_ids")
        if args.other is not None:
            inventory["shared_ids"] = len(
                {row["id"] for row in documents(args.snapshot)}
                & {row["id"] for row in documents(args.other)}
            )
            inventory["other_sha256"] = digest(args.other / "documents.jsonl")
        result = inventory
    elif args.command == "coverage":
        result = coverage(args.snapshot)
    elif args.command == "groups":
        result = grouping_baseline(args.snapshot)
    elif args.command == "seeds":
        result = seed_baseline(args.snapshot)
    elif args.command == "rank":
        if args.output is None or args.now is None or args.now.tzinfo is None:
            parser.error("rank needs --output and timezone-aware --now")
        labels = read_labels()
        protected = {value for row in labels if row["split"] == "test" for value in identities(row)}
        seed = first_training_seed(
            args.snapshot, set(label_inventory(args.snapshot)["training_ids"]), protected
        )
        if seed is None:
            parser.error("rank needs a training-only seed outside every protected story group")
        result = rank_cases(
            args.snapshot, args.output, [{"seed_id": seed}], now=args.now, excluded_ids=protected,
            aliases={value: identities(row) for row in labels for value in identities(row)},
        )
    elif args.command == "freeze-inputs":
        if args.output is None:
            parser.error("freeze-inputs needs --output")
        result = freeze_inputs(args.snapshot, args.output)
    else:
        if args.output is None or args.inputs is None or args.bundle is None:
            parser.error("classify needs --inputs, --output and --bundle")
        result = classify_snapshot(args.snapshot, args.inputs, args.output, args.bundle)
        libraries = CLASSIFIER_LIBRARIES
    print(json.dumps({
        "command": args.command, "snapshot": args.snapshot.name,
        "snapshot_sha256": digest(args.snapshot / "documents.jsonl"),
        **result, **provenance(*libraries),
    }, indent=2))


if __name__ == "__main__":
    main()