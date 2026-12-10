"""Check the already-running local reader. Save IDs and scores, never article text."""

from __future__ import annotations

import argparse
import hashlib
import json
import subprocess
from datetime import UTC, datetime
from pathlib import Path
from urllib.error import HTTPError
from urllib.request import ProxyHandler, Request, build_opener

ROOT = Path(__file__).resolve().parents[2]
BASE = "http://127.0.0.1:8090"
OPENER = build_opener(ProxyHandler({}))
FIELDS = (
    "id", "score", "reason", "topic", "classification_status", "group",
    "published_at", "collected_at", "date_verified", "fresh", "source_name",
)


def request(path: str, payload: dict | None = None, *, base: str = BASE) -> tuple[int, dict]:
    headers = {"Accept": "application/json"}
    body = None
    if payload is not None:
        body = json.dumps(payload).encode()
        headers.update({"Content-Type": "application/json", "Origin": BASE})
    wanted = Request(base + path, data=body, headers=headers)
    try:
        with OPENER.open(wanted, timeout=30) as response:
            return response.status, json.load(response)
    except HTTPError as error:
        return error.code, json.load(error)


def check_case(name: str, payload: dict) -> dict:
    status, data = request("/api/v1/recommendations", payload)
    if status != 200:
        return {"name": name, "input": payload, "http_status": status, "pass": False, "error": data}
    items = [{key: item[key] for key in FIELDS if key in item} for item in data["items"]]
    ids = [item["id"] for item in items]
    exclusions = set(payload["liked"] + payload["disliked"] + payload["viewed"])
    expected_reason = "Based on your selections" if payload["liked"] else "Newest verified news"
    if payload.get("window") == "yesterday" and not payload["liked"]:
        expected_reason = "Published yesterday"
    checks = {
        "nonempty": bool(items),
        "requested_count": len(items) == payload["limit"],
        "unique_ids": len(set(ids)) == len(ids),
        "excluded_history": not exclusions.intersection(ids),
        "no_missing_database_rows": not data.get("unavailable_ids"),
        "expected_reason": all(item["reason"] == expected_reason for item in items),
        "method": data["method"] == payload["method"],
    }
    if payload.get("window") == "fresh":
        checks["all_fresh_verified"] = all(item["fresh"] and item["date_verified"] for item in items)
        now = datetime.now(UTC)
        checks["publication_age_zero_to_30_days"] = all(
            0 <= (now - datetime.fromisoformat(item["published_at"])).total_seconds() <= 30 * 86_400
            for item in items
        )
    if payload.get("window") == "yesterday":
        from zoneinfo import ZoneInfo

        checks["publication_day_matches_edition"] = all(
            datetime.fromisoformat(item["published_at"]).astimezone(ZoneInfo("Asia/Kolkata")).date().isoformat()
            == data["edition_date"] for item in items
        )
    return {
        "name": name, "input": payload, "http_status": status,
        "snapshot_id": data["snapshot_id"], "method": data["method"],
        "edition_date": data.get("edition_date"), "exhausted": data["exhausted"],
        "unavailable_ids": data.get("unavailable_ids", []), "items": items,
        "checks": checks, "pass": all(checks.values()),
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--liked", nargs="+", required=True, help="Synthetic interest IDs chosen in the live reader")
    parser.add_argument("--output", type=Path, default=ROOT / "submission/evidence/logs/local-demo.json")
    args = parser.parse_args()
    health = {}
    for service, port in (("classifier", 8000), ("ranker", 8001), ("collector", 8080), ("web", 8090)):
        status, data = request("/health/ready", base=f"http://127.0.0.1:{port}")
        health[service] = {"http_status": status, "body": data}
    status, meta = request("/api/v1/recommendations/meta")
    if status != 200:
        raise RuntimeError(f"reader metadata returned HTTP {status}")
    session_status, session = request("/api/v1/session")
    empty = {"liked": [], "disliked": [], "viewed": [], "method": "tfidf", "limit": 25, "window": "fresh"}
    cases = [check_case("new_reader_no_history", empty)]
    for method in ("tfidf", "svd", "neural"):
        cases.append(check_case("returning_reader_" + method, {**empty, "liked": args.liked, "method": method}))
    cases.append(check_case("returning_reader_repeat_tfidf", {**empty, "liked": args.liked}))
    cases.append(check_case("new_reader_yesterday", {**empty, "window": "yesterday", "limit": 10}))
    ids = lambda case: [item["id"] for item in case.get("items", [])]
    repeat_matches = ids(cases[1]) == ids(cases[4])
    personalized_order_changed = ids(cases[0]) != ids(cases[1])
    now = datetime.now(UTC).isoformat()
    result = {
        "started_and_completed_at_note": "Timestamp below is the end of this short sequential probe.",
        "at": now,
        "reviewed_commit": subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=ROOT, text=True).strip(),
        "command": ["ml/.venv/bin/python", "-B", "submission/evidence/verify_local.py", "--liked", *args.liked],
        "scope": "Existing localhost services and public-news IDs; synthetic interests, no real reader history.",
        "not_proved": [
            "User satisfaction or ranking quality",
            "Google sign-in or a persistent server-side reader profile",
            "New ingestion-to-ranking latency or production deployment",
            "Automatic item cold start outside the frozen index",
        ],
        "health": health,
        "session": {"http_status": session_status, "auth_enabled": session.get("auth_enabled"), "signed_in": session.get("signed_in")},
        "metadata": {key: meta.get(key) for key in (
            "snapshot_id", "articles", "windows", "default_method", "edition_date",
            "edition_timezone", "publication_range", "collected_before", "methods", "domains",
        )},
        "cases": cases,
        "repeat_tfidf_ids_match": repeat_matches,
        "personalized_order_changed": personalized_order_changed,
        "pass": all(value["http_status"] == 200 for value in health.values())
        and all(case["pass"] for case in cases) and repeat_matches and personalized_order_changed,
        "probe_sha256": hashlib.sha256(Path(__file__).read_bytes()).hexdigest(),
    }
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(result, indent=2) + "\n", encoding="utf-8")
    print(json.dumps({
        "pass": result["pass"], "cases": len(cases), "snapshot": meta["snapshot_id"],
        "health_http": {name: value["http_status"] for name, value in health.items()},
        "case_results": [{"name": case["name"], "pass": case["pass"], "items": len(case.get("items", []))} for case in cases],
        "output": str(args.output.relative_to(ROOT)),
    }, indent=2))
    if not result["pass"]:
        raise SystemExit(1)


if __name__ == "__main__":
    main()
