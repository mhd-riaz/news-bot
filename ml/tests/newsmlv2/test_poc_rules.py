"""POC.6 tests use made-up stories, names and vectors only; never the real corpus, mlxtend or the spaCy model."""

from __future__ import annotations

import csv
import hashlib
import importlib.util
import io
import itertools
import json
import random
import socket
import sys
from collections import Counter
from datetime import UTC, date, datetime, timedelta, timezone
from fractions import Fraction
from pathlib import Path

import numpy as np
import pandas as pd
import pytest
from scipy import sparse

spec = importlib.util.spec_from_file_location("poc6_rules", Path(__file__).parents[2] / "poc/poc6_rules.py")
assert spec is not None and spec.loader is not None
p = importlib.util.module_from_spec(spec)
sys.modules[spec.name] = p  # dataclasses look their module up here
spec.loader.exec_module(p)

INDIA = timezone(timedelta(hours=5, minutes=30))


def reference_fpgrowth(frame: pd.DataFrame, min_support: float, use_colnames: bool, max_len: int) -> pd.DataFrame:
    """A plain stand-in for mlxtend's fpgrowth (singles and pairs only), reading the same one-hot table."""
    assert use_colnames and max_len == 2
    table, columns = frame.to_numpy(dtype=bool), list(frame.columns)
    n, found = len(table), []
    for k in range(len(columns)):
        if table[:, k].sum() / n >= min_support:
            found.append((table[:, k].sum() / n, frozenset([columns[k]])))
    for i, j in itertools.combinations(range(len(columns)), 2):
        both = int((table[:, i] & table[:, j]).sum())
        if both / n >= min_support:
            found.append((both / n, frozenset([columns[i], columns[j]])))
    return pd.DataFrame({"support": [s for s, _ in found], "itemsets": [i for _, i in found]})


def brute_rules(baskets: list[list[str]]) -> list[tuple[str, str, int]]:
    n = len(baskets)
    counts = Counter(item for basket in baskets for item in basket)
    kept = {item: c for item, c in counts.items() if c * 5 <= n and c * 500 >= n}
    pairs = Counter(pair for basket in baskets
                    for pair in itertools.combinations(sorted(i for i in basket if i in kept), 2))
    rules = []
    for (a, b), c in pairs.items():
        if c * 500 >= n and c * n > kept[a] * kept[b]:
            rules += [(a, b, c), (b, a, c)]
    return sorted(rules)


def random_baskets(rng: random.Random, n: int = 600) -> list[list[str]]:
    vocabulary = [f"ent:name{k}" for k in range(40)] + [f"topic:t{k}" for k in range(4)]
    baskets = []
    for _ in range(n):
        size = rng.randint(0, 6)
        items = set(rng.sample(vocabulary[:40], size))
        if rng.random() < 0.1:  # a strong pair, so some lifts are well above 1
            items |= {"ent:name0", "ent:name1"}
        items.add(rng.choice(vocabulary[40:]))
        baskets.append(sorted(items))
    return baskets


# --- names ----------------------------------------------------------------------------------------------

@pytest.mark.parametrize(("text", "expected"), [
    ("The U.S.", "us"),
    ("Narendra Modi\u2019s", "narendra modi"),
    ("  the   Hindu  ", "hindu"),
    ("ISRO's", "isro"),
    ("Children's Hospital", "children's hospital"),
    ("theatre", "theatre"),
    ("\u216b Corp", "xii corp"),
    ("\u201cOpenAI\u201d", "openai"),
    ("A", None),
    ("x.", None),
    ("2024", None),
    ("--", None),
])
def test_clean_name_follows_the_fixed_order(text: str, expected: str | None) -> None:
    assert p.clean_name(text) == expected


def test_story_names_map_a_surname_only_to_one_longer_person() -> None:
    found = [["Narendra Modi", "PERSON"], ["Modi", "PERSON"], ["BJP", "ORG"], ["2024", "DATE"],
             ["Rahul Gandhi", "PERSON"], ["Sonia Gandhi", "PERSON"], ["Gandhi", "PERSON"],
             ["Huang", "ORG"], ["Jensen Huang", "PERSON"], ["The Hindu", "ORG"]]
    assert p.story_names(found, {"hindu"}) == {
        "narendra modi", "bjp", "rahul gandhi", "sonia gandhi", "gandhi", "huang", "jensen huang"}
    with pytest.raises(ValueError, match="unknown entity label"):
        p.story_names([["x y", "MADE_UP"]], set())


def test_article_baskets_use_own_publisher_and_skip_unsorted_topics() -> None:
    rows = [{"id": "a", "publisher": "The Hindu", "source_name": "NDTV News"},
            {"id": "b", "publisher": "Reuters", "source_name": ""}]
    entities = [[["The Hindu", "ORG"], ["NDTV News", "ORG"], ["Chennai", "GPE"]], [["Reuters", "ORG"]]]
    assert p.article_baskets(rows, entities, {"a": "politics", "b": "unsorted"}) == [
        ["ent:chennai", "topic:politics"], []]


# --- article rules --------------------------------------------------------------------------------------

def test_support_cutoffs_are_exact_integers() -> None:
    assert not p.over_max(100, 500) and p.over_max(101, 500)
    assert p.at_floor(1, 500) and not p.at_floor(1, 501) and p.at_floor(2, 501)
    assert list(p.frequent_columns(np.array([0, 1, 2, 100, 101]), 500)) == [1, 2, 3]


def test_mine_rules_matches_brute_force_pair_counts() -> None:
    rng = random.Random(20261207)
    for _ in range(5):
        baskets = random_baskets(rng)
        mined = p.mine_rules(baskets, fpgrowth=reference_fpgrowth)
        assert [(r["left"], r["right"], r["both"]) for r in mined["rules"]] == brute_rules(baskets)
        assert mined["rules"], "the made-up baskets must give some rules"
        for rule in mined["rules"]:
            assert rule["left_count"] == mined["frequent_items"][rule["left"]]
            assert rule["right_count"] == mined["frequent_items"][rule["right"]]


@pytest.mark.parametrize(("together", "kept"), [(20, False), (21, True)])
def test_mine_rules_drop_items_above_twenty_percent_and_need_lift_above_one(together: int, kept: bool) -> None:
    baskets = [[] for _ in range(1000)]
    for k in range(201):  # in 20.1% of baskets: dropped before mining
        baskets[k].append("ent:a")
    for k in range(300, 400):  # always together: lift 10
        baskets[k] += ["ent:b", "ent:c"]
    for k in range(200):  # g in exactly 20% (kept) and h in 100; 20 together is lift exactly 1
        baskets[k].append("ent:g")
    for k in range(200 - together, 300 - together):
        baskets[k].append("ent:h")
    mined = p.mine_rules([sorted(b) for b in baskets], fpgrowth=reference_fpgrowth)
    assert mined["above_max"] == ["ent:a"] and mined["frequent_pairs"] == 2
    expected = {("ent:b", "ent:c"), ("ent:c", "ent:b")} | ({("ent:g", "ent:h"), ("ent:h", "ent:g")} if kept else set())
    assert {(r["left"], r["right"]) for r in mined["rules"]} == expected


@pytest.mark.parametrize("fault", ["drops an item", "triple", "fraction"])
def test_mine_rules_refuses_an_inconsistent_miner(fault: str) -> None:
    baskets = random_baskets(random.Random(1))

    def broken(frame, **kwargs):
        found = reference_fpgrowth(frame, **kwargs)
        if fault == "drops an item":
            return found[found["itemsets"].map(len) == 2].reset_index(drop=True)
        if fault == "triple":
            extra = pd.DataFrame({"support": [0.5], "itemsets": [frozenset(list(frame.columns)[:3])]})
            return pd.concat([found, extra], ignore_index=True)
        found.loc[0, "support"] += 0.3 / len(frame)
        return found

    with pytest.raises(ValueError):
        p.mine_rules(baskets, fpgrowth=broken)


def rule(left: str, right: str, both: int, left_count: int, right_count: int) -> dict:
    return {"left": left, "right": right, "both": both, "left_count": left_count, "right_count": right_count}


def test_top_rules_keep_one_direction_and_rank_by_support_times_lift() -> None:
    rules = [
        rule("ent:a", "ent:b", 10, 20, 10), rule("ent:b", "ent:a", 10, 10, 20),  # b => a has higher confidence
        rule("ent:c", "ent:d", 10, 10, 10), rule("ent:d", "ent:c", 10, 10, 10),  # tie: alphabetical left
        rule("ent:e", "ent:f", 20, 40, 40), rule("ent:f", "ent:e", 20, 40, 40),  # score 0.25, more support
        rule("ent:g", "ent:h", 5, 20, 20), rule("ent:h", "ent:g", 5, 20, 20),  # score 0.0625
        rule("ent:i", "ent:j", 10, 40, 40), rule("ent:j", "ent:i", 10, 40, 40),  # score 0.0625, more support
    ]
    top, distinct = p.top_rules(rules, count=4)
    assert distinct == 5
    assert [(r["left"], r["right"]) for r in top] == [
        ("ent:c", "ent:d"), ("ent:b", "ent:a"), ("ent:e", "ent:f"), ("ent:i", "ent:j")]
    assert p.score(top[0]) == 1 and p.score(top[1]) == Fraction(1, 2)


def test_subset_positions_are_fixed_sorted_and_distinct() -> None:
    first, second = p.subset_positions(500, 300), p.subset_positions(500, 300)
    assert first == second == sorted(set(first)) and len(first) == 300 and first[-1] < 500


# --- follow-ups -----------------------------------------------------------------------------------------

def test_verified_time_needs_a_verified_time_zone_aware_date() -> None:
    assert p.verified_time({"date_verified": True, "published_at": "2026-11-24T10:00:00+00:00"}) is not None
    for row in ({"date_verified": False, "published_at": "2026-11-24T10:00:00+00:00"},
                {"date_verified": True, "published_at": "2026-11-24T10:00:00"},
                {"date_verified": True, "published_at": "not a date"}, {"date_verified": True}):
        assert p.verified_time(row) is None


def test_group_table_uses_the_earliest_verified_time_and_its_india_date() -> None:
    utc = datetime(2026, 11, 24, 18, 40, tzinfo=UTC)  # 00:10 on 25 Nov in India
    table = p.group_table(
        ["s1", "s2", "s3", "s4", "s5"], ["g1", "g1", "g2", "g2", "g3"],
        [utc + timedelta(hours=1), utc, utc.astimezone(INDIA), utc, None])
    assert set(table) == {"g1", "g2"}
    assert table["g1"].first == 1 and table["g1"].day == date(2026, 11, 25)
    assert table["g2"].first == 2  # equal instants: the smaller story ID


def brute_followups(table: dict, names: dict, tfidf: sparse.csr_matrix) -> tuple[set, list, int]:
    seeds = sorted(g for g, info in table.items() if info.day in p.SEED_DAYS)
    later_of = {s: [g for g, info in table.items() if 1 <= (info.day - table[s].day).days <= 7] for s in seeds}
    t0 = {s: {f"t0:{n}" for n in names.get(s, ())} for s in seeds}
    t1 = {s: {f"t1:{n}" for g in later_of[s] if names.get(g, frozenset()) & names.get(s, frozenset())
              for n in names[g]} for s in seeds}
    total = len(seeds)
    counts = Counter(i for s in seeds for i in t0[s] | t1[s])
    kept = {i for i, c in counts.items() if c * 5 <= total and c * 500 >= total}
    together = Counter((a, b) for s in seeds for a in t0[s] & kept for b in t1[s] & kept)
    rules = {(a[3:], b[3:], both) for (a, b), both in together.items()
             if both * 500 >= total and both * total > counts[a] * counts[b]}
    allowed = {(a, b) for a, b, _ in rules}
    dense = tfidf.toarray()
    links = []
    for s in seeds:
        for g in later_of[s]:
            cosine = float(np.float32(dense[table[s].first] @ dense[table[g].first]))
            matched = sorted([a, b] for a in names.get(s, ()) for b in names.get(g, ()) if (a, b) in allowed)
            if cosine >= p.COSINE_CUT and matched:
                links.append((s, g, matched))
    below_floor = sum(1 for c in counts.values() if c * 500 < total)
    return rules, sorted(links), below_floor


def made_up_world(seed: int) -> tuple[dict, dict, sparse.csr_matrix]:
    """1,600 groups over 16 days. One name is in about 35% of groups, so both cutoffs drop items."""
    rng = np.random.default_rng(seed)
    days = [date(2026, 11, 22) + timedelta(days=k) for k in range(16)]
    groups, rows = {}, []
    for k in range(1600):
        day = days[int(rng.integers(len(days)))]
        moment = datetime(day.year, day.month, day.day, 12, tzinfo=INDIA) + timedelta(minutes=int(rng.integers(600)))
        groups[f"g{k:04d}"] = p.Group(f"g{k:04d}", k, moment, day)
        topic = int(rng.integers(6))
        vector = np.zeros(12, dtype=np.float32)
        vector[topic * 2] = 1.0
        vector[topic * 2 + 1] = float(rng.choice([0.0, 0.9, 1.4]))
        rows.append(vector / np.linalg.norm(vector))
    names = {g: frozenset({f"n{int(x)}" for x in rng.choice(600, size=int(rng.integers(0, 4)), replace=False)}
                          | ({"common"} if rng.random() < 0.35 else set()))
             for g in groups}
    return groups, names, sparse.csr_matrix(np.vstack(rows))


@pytest.mark.parametrize("seed", [1, 2, 3])
def test_followups_match_a_brute_force_version_of_the_rules(seed: int) -> None:
    table, names, tfidf = made_up_world(seed)
    result, arrays = p.followups(table, names, tfidf)
    rules = {(arrays["vocabulary"][a], arrays["vocabulary"][b], int(c))
             for a, b, c in zip(arrays["left"], arrays["right"], arrays["both"], strict=True)}
    expected_rules, expected_links, below_floor = brute_followups(table, names, tfidf)
    assert rules == expected_rules and rules
    assert result["t0_above_max"] and result["t1_above_max"] and below_floor
    assert sorted((link["seed"], link["later"], link["rules"]) for link in result["links"]) == expected_links
    assert result["links"] and result["backward_links"] == 0
    for link in result["links"]:
        assert 1 <= (date.fromisoformat(link["later_day"]) - date.fromisoformat(link["seed_day"])).days <= 7


def test_followup_links_need_the_window_the_cosine_cut_and_a_rule() -> None:
    day = date(2026, 11, 29)  # the last seed day, so the later groups are not seeds themselves
    at = lambda d: datetime(d.year, d.month, d.day, 12, tzinfo=INDIA)  # noqa: E731
    table, names, vectors = {}, {}, []

    def add(group: str, when: date, found: set[str], vector: list[float]) -> None:
        table[group] = p.Group(group, len(vectors), at(when), when)
        names[group] = frozenset(found)
        vectors.append(vector)

    for k in range(1000):  # filler seeds: a stays under 20% of seed baskets; the z names are each too rare
        add(f"f{k:04d}", day, {"a"} if k < 150 else {f"z{k}"}, [0.0, 0.0, 1.0])
    add("s", day, {"a"}, [1.0, 0.0, 0.0])
    add("exact", day + timedelta(days=1), {"a", "b"}, [0.6, 0.8, 0.0])  # cosine 0.6 in float32: kept
    add("below", day + timedelta(days=2), {"a", "b"}, [0.5999, 0.80007, 0.0])
    add("too_late", day + timedelta(days=8), {"a", "b"}, [1.0, 0.0, 0.0])
    add("same_day", day, {"a", "b"}, [1.0, 0.0, 0.0])
    add("no_rule", day + timedelta(days=3), {"y"}, [1.0, 0.0, 0.0])
    result, _ = p.followups(table, names, sparse.csr_matrix(np.array(vectors, dtype=np.float32)))
    from_s = {link["later"] for link in result["links"] if link["seed"] == "s"}
    assert from_s == {"exact"}


@pytest.mark.parametrize(("together", "linked"), [(40, False), (41, True)])
def test_followup_rules_need_lift_above_one(together: int, linked: bool) -> None:
    # 1,000 seeds: a in 200 of them, b in 200 seed baskets (through a later group that shares a private name).
    # They meet in `together` seeds; 40 gives lift exactly 1, so the rule a => b is dropped and x gets no link.
    # The seeds are on 29 Nov, the last seed day, so the later groups are not seeds themselves.
    day = date(2026, 11, 29)
    at = lambda d: datetime(d.year, d.month, d.day, 12, tzinfo=INDIA)  # noqa: E731
    table, names, vectors = {}, {}, []

    def add(group: str, when: date, found: set[str], vector: list[float]) -> None:
        table[group] = p.Group(group, len(vectors), at(when), when)
        names[group] = frozenset(found)
        vectors.append(vector)

    with_b = range(200 - together, 400 - together)
    for k in range(1000):
        add(f"s{k:04d}", day, {f"key{k}"} | ({"a"} if k < 200 else set()),
            [1.0, 0.0, 0.0] if k == 0 else [0.0, 0.0, 1.0])
    for k in with_b:
        add(f"l{k:04d}", day + timedelta(days=1), {f"key{k}", "b"}, [0.0, 1.0, 0.0])
    add("y", day + timedelta(days=2), {"b"}, [1.0, 0.0, 0.0])
    result, arrays = p.followups(table, names, sparse.csr_matrix(np.array(vectors, dtype=np.float32)))
    assert len(arrays["left"]) == (1 if linked else 0)
    assert [(link["seed"], link["later"]) for link in result["links"]] == ([("s0000", "y")] if linked else [])


def made_up_links(seeds: int) -> list[dict]:
    links = []
    for k in range(seeds):
        for j, cosine in enumerate((0.7, 0.9, 0.9)):
            links.append({"seed": f"s{k:02d}", "later": f"l{k:02d}{j}", "cosine": cosine, "later_us": 100 - j})
    return links


def test_sample_links_draws_30_seeds_with_their_best_link() -> None:
    sample = p.sample_links(made_up_links(40))
    assert sample["enough"] and sample["linked_seeds"] == 40 and len(sample["links"]) == 30
    assert len({link["seed"] for link in sample["links"]}) == 30
    assert all(link["later"].endswith("2") for link in sample["links"])  # 0.9 twice: the earlier one
    assert p.sample_links(made_up_links(40)) == sample
    assert p.sample_links(made_up_links(30))["enough"]
    short = p.sample_links(made_up_links(29))
    assert not short["enough"] and len(short["links"]) == 87


# --- sheets ---------------------------------------------------------------------------------------------

def test_rule_words_and_formula_safe_cells() -> None:
    spelling = {"jensen huang": "Jensen Huang", "nvidia": "Nvidia"}
    assert p.rule_words(rule("ent:jensen huang", "ent:nvidia", 1, 1, 1), spelling) == (
        "Stories that mention Jensen Huang also tend to mention Nvidia.")
    assert p.rule_words(rule("ent:nvidia", "topic:business_economy", 1, 1, 1), spelling) == (
        "Stories that mention Nvidia also tend to be about business and economy.")
    assert p.rule_words(rule("topic:sport", "ent:x", 1, 1, 1), spelling) == (
        "Stories about sport also tend to mention x.")
    assert [p.sheet_cell(v) for v in ("=1+1", " -x", "@a", "\tz", "plain")] == [
        "'=1+1", "' -x", "'@a", "'\tz", "plain"]


def test_spellings_pick_the_most_common_then_alphabetical() -> None:
    found = [[["Jensen  Huang", "PERSON"], ["Jensen Huang", "PERSON"]], [["JENSEN HUANG", "PERSON"]],
             [["Nvidia", "ORG"], ["NVIDIA", "ORG"], ["2024", "DATE"]]]
    assert p.spellings(found) == {"jensen huang": "Jensen Huang", "nvidia": "NVIDIA"}


def fake_trial(root: Path, commit: str, monkeypatch: pytest.MonkeyPatch) -> tuple[Path, p.Inputs]:
    monkeypatch.setattr(p, "OUTPUT_ROOT", root)
    monkeypatch.setitem(p.STARTUP, "commit", commit)
    snapshot = root / "inputs"
    snapshot.mkdir(parents=True)
    rows = [{"id": f"id{k}", "title": f"=Headline {k}", "publisher": "Pub", "published_at": "2026-11-24T10:00:00+00:00",
             "display_text": f"Short text {k}", "text": "body"} for k in range(4)]
    (snapshot / "documents.jsonl").write_text("".join(json.dumps(r) + "\n" for r in rows))
    (snapshot / "groups.json").write_text(json.dumps([f"g{k}" for k in range(4)]))
    sparse.save_npz(snapshot / "tfidf.npz", sparse.csr_matrix(np.eye(4, dtype=np.float32)))
    topics = snapshot / "topics.json"
    topics.write_text(json.dumps([{"id": f"id{k}", "topic": "sport"} for k in range(4)]))
    inputs = p.Inputs(snapshot, topics, None)
    source = root / commit[:7] / "trial"
    source.mkdir(parents=True)
    entities = [[["Jensen Huang", "PERSON"]], [["Nvidia", "ORG"]], [], []]
    (source / "entities.jsonl").write_text("".join(
        json.dumps({"id": f"id{k}", "entities": e}) + "\n" for k, e in enumerate(entities)))
    stories = {"ids": [r["id"] for r in rows], "groups": [f"g{k}" for k in range(4)], "times": [None] * 4}
    (source / "stories.json").write_text(json.dumps(stories))
    selection = {"rules": [rule("ent:jensen huang", "ent:nvidia", 3, 4, 3), rule("ent:nvidia", "topic:sport", 2, 3, 9)],
                 "links": [{"seed": "g0", "later": "g1", "seed_story": 0, "later_story": 1, "cosine": 0.7}]}
    (source / "selection.json").write_text(json.dumps(selection))
    result = {"selection_sha256": p.json_sha256(selection), "inputs": inputs.hashes(),
              "stories_sha256": p.json_sha256(stories), "ner": {"entities_sha256": p.digest(source / "entities.jsonl")}}
    (source / "result.json").write_text(json.dumps(result))
    return source, inputs


def test_make_sheets_hides_numbers_escapes_formulas_and_lists_shown_stories(
        tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    source, inputs = fake_trial(tmp_path, "abcdef1234", monkeypatch)
    manifest = p.make_sheets(source, tmp_path / "abcdef1" / "sheets", inputs)
    folder = tmp_path / "abcdef1" / "sheets"
    rules = list(csv.DictReader(io.StringIO((folder / "rule-sheet.csv").read_text())))
    assert [list(row) for row in rules][0] == list(p.RULE_FIELDS)
    assert sorted(row["rule"] for row in rules) == [
        "Stories that mention Jensen Huang also tend to mention Nvidia.",
        "Stories that mention Nvidia also tend to be about sport."]
    links = list(csv.DictReader(io.StringIO((folder / "link-sheet.csv").read_text())))
    assert links[0]["headline_first"] == "'=Headline 0" and links[0]["display_later"] == "Short text 1"
    shown = json.loads((folder / "shown-story-ids.json").read_text())
    assert shown == {"stories": ["id0", "id1"], "groups": ["g0", "g1"]}
    for name, expected in manifest["files"].items():
        assert hashlib.sha256((folder / name).read_bytes()).hexdigest() == expected
        assert (folder / name).stat().st_mode & 0o077 == 0
    (source / "selection.json").write_text(json.dumps({"rules": [], "links": []}))
    with pytest.raises(ValueError, match="selection"):
        p.make_sheets(source, tmp_path / "abcdef1" / "again", inputs)


# --- guards and the trial runner --------------------------------------------------------------------------

def test_guards_refuse_wrong_places_files_and_settings(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(p, "OUTPUT_ROOT", tmp_path)
    monkeypatch.setitem(p.STARTUP, "commit", "abcdef1234")
    assert p.private_path(tmp_path / "abcdef1" / "x") == (tmp_path / "abcdef1" / "x").resolve()
    for bad in (tmp_path, tmp_path / "1234567" / "x", tmp_path.parent / "abcdef1"):
        with pytest.raises(ValueError):
            p.private_path(bad)
    (tmp_path / "abcdef1" / "taken").mkdir(parents=True)
    with pytest.raises(FileExistsError):
        p.output_directory(tmp_path / "abcdef1" / "taken")
    assert p.source_path(tmp_path / "1234567" / "trial") == (tmp_path / "1234567" / "trial").resolve()
    with pytest.raises(ValueError):
        p.source_path(tmp_path / "trial-without-commit")
    monkeypatch.setenv("NEWS_ENV_FILE", "/tmp/real.env")
    with pytest.raises(RuntimeError):
        p.require_no_env_file()
    monkeypatch.setitem(p.STARTUP, "extras", {"mlxtend": None, "en_core_web_sm": "3.8.0"})
    with pytest.raises(RuntimeError):
        p.require_extras()
    monkeypatch.setattr(p, "SEED", p.ACCEPTANCE_SEED)
    with pytest.raises(RuntimeError):
        p.require_development_seed()
    with p.offline(), pytest.raises(RuntimeError, match="offline"):
        socket.create_connection(("127.0.0.1", 9))
    _, inputs = fake_trial(tmp_path / "files", "abcdef1234", monkeypatch)
    with pytest.raises(ValueError, match="pinned"):
        p.Inputs(inputs.snapshot, inputs.topics, {**inputs.hashes(), "groups.json": "0" * 64}).hashes()
    with pytest.raises(ValueError, match="real inputs"):
        p.run_child(inputs, tmp_path, "subset", 1)



def test_trial_runs_each_step_in_order_and_scores_the_offline_bars(tmp_path: Path,
                                                                   monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(p, "OUTPUT_ROOT", tmp_path)
    monkeypatch.setitem(p.STARTUP, "commit", "abcdef1234")
    same = {key: p.STARTUP[key] for key in p.SAME_IN_EVERY_RUN}
    full = p.mine_rules(random_baskets(random.Random(3)), fpgrowth=reference_fpgrowth)
    links = {"backward_links": 0, "links": made_up_links(31)}
    calls, timing = [], {"subset": [10.0, 60.0, 59.0]}

    def spawn(inputs, output, step, repeat):
        calls.append((step, repeat))
        if step == "prepare":
            p.save(output / "prepare.json", {**same, "inputs": {}, "stories": 4, "ner": {}, "ner_seconds": 1.0,
                                             "entity_mentions": 0, "entities_sha256": "e", "peak_memory_bytes": {},
                                             "baskets_sha256": "b", "stories_sha256": "s"})
            return
        output_value = full if step in ("subset", "full") else links
        if step != "followups":
            p.save(output / f"{step}-{repeat}.rules.json", output_value)
        else:
            p.save(output / f"{step}-{repeat}.links.json", output_value)
        p.save(output / f"{step}-{repeat}.json", {**same, "output_sha256": p.json_sha256(output_value),
                                                  "seconds": timing.get(step, [1.0] * 3)[repeat - 1],
                                                  "peak_memory_bytes": {}})

    result = p.trial(p.REAL, tmp_path / "abcdef1" / "trial", spawn=spawn)
    assert calls == [("prepare", 1)] + [(s, k) for s in ("subset", "full", "followups") for k in (1, 2, 3)]
    assert result["bars"]["mining_time"]["met"] and result["bars"]["mining_time"]["slowest_seconds"] == 60.0
    assert result["bars"]["linked_seeds"]["met"] and result["bars"]["forward"]["met"]
    assert result["bars"]["rules_available"]["met"] is (result["bars"]["rules_available"]["distinct_pairs"] >= 50)
    selection = json.loads((tmp_path / "abcdef1" / "trial" / "selection.json").read_text())
    assert p.json_sha256(selection) == result["selection_sha256"]

    timing["subset"] = [1.0, 60.01, 1.0]
    calls.clear()
    assert not p.trial(p.REAL, tmp_path / "abcdef1" / "slow", spawn=spawn)["bars"]["mining_time"]["met"]

    def differs(inputs, output, step, repeat):
        spawn(inputs, output, step, repeat)
        if step == "full" and repeat == 2:
            record = json.loads((output / "full-2.json").read_text())
            (output / "full-2.json").write_text(json.dumps({**record, "output_sha256": "other"}))

    with pytest.raises(ValueError, match="different outputs"):
        p.trial(p.REAL, tmp_path / "abcdef1" / "differs", spawn=differs)

    def other_code(inputs, output, step, repeat):
        spawn(inputs, output, step, repeat)
        if step == "followups" and repeat == 3:
            record = json.loads((output / "followups-3.json").read_text())
            (output / "followups-3.json").write_text(json.dumps({**record, "commit": "0" * 40}))

    with pytest.raises(ValueError, match="different code"):
        p.trial(p.REAL, tmp_path / "abcdef1" / "other", spawn=other_code)


def test_run_step_refuses_baskets_changed_after_prepare(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    source, inputs = fake_trial(tmp_path, "abcdef1234", monkeypatch)
    baskets = [["ent:a"], ["ent:b"], [], []]
    p.save(source / "baskets.json", [["ent:a"], ["ent:c"], [], []])
    p.save(source / "prepare.json", {"inputs": inputs.hashes(), "baskets_sha256": p.json_sha256(baskets)})
    with pytest.raises(ValueError, match="baskets changed"):
        p.run_step(inputs, source, "full", 1)


def test_read_inputs_checks_alignment_and_topics(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _, inputs = fake_trial(tmp_path, "abcdef1234", monkeypatch)
    rows, groups, topics, hashes = p.read_inputs(inputs)
    assert len(rows) == len(groups) == len(topics) == 4 and set(hashes) == set(p.EXPECTED)
    inputs.topics.write_text(json.dumps([{"id": "id0", "topic": "sport"}]))
    with pytest.raises(ValueError, match="V4 topics"):
        p.read_inputs(inputs)

