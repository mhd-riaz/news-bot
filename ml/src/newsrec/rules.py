"""Frequent itemsets with Apriori and FP-Growth, and the association rules they support.

Both miners take the same baskets (sets of hashable items) and an absolute minimum
count, and return {frozenset(items): count}. They must agree exactly; the snapshot
build checks that and reports how long each took.
"""

from __future__ import annotations

from collections import Counter, defaultdict
from collections.abc import Iterable, Sequence
from itertools import combinations
from typing import Any

Baskets = Sequence[frozenset[str]]


# apriori
#
# Description: Find every itemset in at least min_count baskets, one size at a time.
#
# Params:
# baskets - Sets of items, one per article.
# min_count - Least number of baskets an itemset must appear in.
# max_len - Largest itemset size to search (default: 3).
def apriori(baskets: Baskets, min_count: int, max_len: int = 3) -> dict[frozenset[str], int]:
    """Level-wise search: a k-itemset can only be frequent if all its (k-1)-subsets are."""
    counts = Counter(item for basket in baskets for item in basket)
    current = {frozenset([item]): count for item, count in counts.items() if count >= min_count}
    frequent = dict(current)
    size = 2
    while current and size <= max_len:
        previous = sorted(tuple(sorted(itemset)) for itemset in current)
        candidates: set[frozenset[str]] = set()
        for i, left in enumerate(previous):
            for right in previous[i + 1:]:
                if left[:-1] != right[:-1]:
                    break
                joined = (*left, right[-1])
                if all(frozenset(subset) in current for subset in combinations(joined, size - 1)):
                    candidates.add(frozenset(joined))
        tally: Counter[frozenset[str]] = Counter()
        for basket in baskets:
            if len(basket) < size:
                continue
            for combo in combinations(sorted(basket), size):
                itemset = frozenset(combo)
                if itemset in candidates:
                    tally[itemset] += 1
        current = {itemset: count for itemset, count in tally.items() if count >= min_count}
        frequent.update(current)
        size += 1
    return frequent


class _Node:
    __slots__ = ("item", "count", "parent", "children")

    def __init__(self, item: str | None, parent: _Node | None) -> None:
        self.item = item
        self.count = 0
        self.parent = parent
        self.children: dict[str, _Node] = {}


def _tree(transactions: Iterable[tuple[Sequence[str], int]], counts: dict[str, int]) -> dict[str, list[_Node]]:
    """Insert each transaction, most frequent item first, so shared prefixes share nodes."""
    root = _Node(None, None)
    header: dict[str, list[_Node]] = defaultdict(list)
    for items, count in transactions:
        node = root
        for item in sorted((item for item in items if item in counts), key=lambda item: (-counts[item], item)):
            child = node.children.get(item)
            if child is None:
                child = _Node(item, node)
                node.children[item] = child
                header[item].append(child)
            child.count += count
            node = child
    return header


def _mine(
    header: dict[str, list[_Node]], counts: dict[str, int], suffix: frozenset[str],
    min_count: int, max_len: int, out: dict[frozenset[str], int],
) -> None:
    for item in sorted(counts, key=lambda item: (counts[item], item)):
        itemset = suffix | {item}
        out[itemset] = counts[item]
        if len(itemset) >= max_len:
            continue
        paths = []
        for node in header[item]:
            path = []
            parent = node.parent
            while parent is not None and parent.item is not None:
                path.append(parent.item)
                parent = parent.parent
            if path:
                paths.append((path, node.count))
        conditional: Counter[str] = Counter()
        for path, count in paths:
            for step in path:
                conditional[step] += count
        kept = {step: count for step, count in conditional.items() if count >= min_count}
        if kept:
            _mine(_tree(paths, kept), kept, itemset, min_count, max_len, out)


# fpgrowth
#
# Description: Find the same itemsets as apriori from a compressed prefix tree.
#
# Params:
# baskets - Sets of items, one per article.
# min_count - Least number of baskets an itemset must appear in.
# max_len - Largest itemset size to search (default: 3).
def fpgrowth(baskets: Baskets, min_count: int, max_len: int = 3) -> dict[frozenset[str], int]:
    """Compress the baskets into a prefix tree once, then mine it without rescanning them."""
    counts = Counter(item for basket in baskets for item in basket)
    kept = {item: count for item, count in counts.items() if count >= min_count}
    out: dict[frozenset[str], int] = {}
    _mine(_tree(((list(basket), 1) for basket in baskets), kept), kept, frozenset(), min_count, max_len, out)
    return out


# association_rules
#
# Description: Turn frequent itemsets into rules A -> C with support, confidence and
# lift.
#
# Params:
# itemsets - Frequent itemsets and their counts.
# baskets - Number of baskets mined.
# min_confidence - Least share of A's baskets that also hold C.
# min_lift - Least ratio of that share to C's overall share.
# limit - Most rules to keep, strongest lift first.
def association_rules(
    itemsets: dict[frozenset[str], int], baskets: int, *,
    min_confidence: float = 0.3, min_lift: float = 2.0, limit: int = 150,
) -> list[dict[str, Any]]:
    """Every rule A -> C from a frequent itemset, kept when it is both reliable and surprising."""
    rules = []
    for items, count in itemsets.items():
        if len(items) < 2:
            continue
        for size in range(1, len(items)):
            for antecedent in combinations(sorted(items), size):
                left = frozenset(antecedent)
                right = items - left
                confidence = count / itemsets[left]
                lift = confidence / (itemsets[right] / baskets)
                if confidence >= min_confidence and lift >= min_lift:
                    rules.append({
                        "antecedent": sorted(left), "consequent": sorted(right), "count": count,
                        "support": round(count / baskets, 5), "confidence": round(confidence, 4),
                        "lift": round(lift, 3),
                    })
    rules.sort(key=lambda rule: (-rule["lift"], -rule["count"], rule["antecedent"], rule["consequent"]))
    return rules[:limit]
