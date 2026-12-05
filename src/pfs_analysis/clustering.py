"""Grouping near-duplicates, so selection covers the event instead of one moment of it.

A photo folder from a company party is not 148 distinct scenes: it is a few dozen moments
shot five times each. A ranker without clustering picks the five best frames of the same
toast, and the film shows one table.

This clusters on **what the VLM saw**, not on pixels: perceptual-hash dedupe already
happened in ingest (S2), so what survives to here are *different frames of the same moment*
— same room, same activity, often the same people — which a phash treats as distinct and a
description does not.

Single-link agglomeration over an explicit similarity, because the failure mode to avoid is
a near-duplicate pair landing in different clusters; chaining two moments together through
an intermediate frame costs one lost cluster, while splitting a duplicate pair costs a
visibly repeated shot in the film.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

from .schema import PhotoAnalysis

#: Weights sum to 1.0. Setting dominates: two photos in different rooms are not the same
#: moment however similar their objects are.
W_SETTING = 0.45
W_ACTIVITY = 0.25
W_FEATURES = 0.30

#: Same setting + same activity == 0.70 and clusters on its own, which is the intended
#: definition of "the same moment". Same setting alone (0.45 + at most 0.30) needs strong
#: feature overlap to reach it.
DUPLICATE_THRESHOLD = 0.70

_STOPWORDS = frozenset(
    {"a", "an", "the", "of", "with", "and", "in", "on", "at", "his", "her", "their", "some", "to"}
)


def _tokens(*texts: str) -> frozenset[str]:
    words: list[str] = []
    for text in texts:
        words += re.findall(r"[a-z0-9]+", text.lower())
    return frozenset(w for w in words if w not in _STOPWORDS)


def feature_tokens(analysis: PhotoAnalysis) -> frozenset[str]:
    """The bag of words that describes the moment, excluding setting and activity (they are
    scored separately) and excluding people descriptors (clothing wording drifts between
    photos of the same person and would depress the score for true duplicates)."""
    return _tokens(*analysis.text_and_objects)


def _jaccard(a: frozenset[str], b: frozenset[str]) -> float:
    if not a and not b:
        return 1.0
    if not a or not b:
        return 0.0
    return len(a & b) / len(a | b)


def similarity(a: PhotoAnalysis, b: PhotoAnalysis) -> float:
    """0.0-1.0. Symmetric, and identical inputs score 1.0."""
    setting = 1.0 if a.setting == b.setting else 0.0
    activity = 1.0 if a.activity == b.activity else 0.0
    features = _jaccard(feature_tokens(a), feature_tokens(b))
    return round(W_SETTING * setting + W_ACTIVITY * activity + W_FEATURES * features, 6)


@dataclass(frozen=True)
class Cluster:
    """`key` is the lowest member asset id, so the same corpus yields the same keys."""

    key: str
    members: tuple[str, ...]

    def __len__(self) -> int:
        return len(self.members)


def cluster(
    analyses: tuple[PhotoAnalysis, ...] | list[PhotoAnalysis],
    threshold: float = DUPLICATE_THRESHOLD,
) -> tuple[Cluster, ...]:
    """Single-link clusters, ordered by key. Deterministic for any input order."""
    ordered = sorted(analyses, key=lambda a: a.asset_id)
    parent: dict[str, str] = {a.asset_id: a.asset_id for a in ordered}

    def find(x: str) -> str:
        while parent[x] != x:
            parent[x] = parent[parent[x]]
            x = parent[x]
        return x

    def union(x: str, y: str) -> None:
        rx, ry = find(x), find(y)
        if rx == ry:
            return
        # Always keep the lexicographically smaller root, so keys don't depend on the order
        # pairs happened to be compared in.
        lo, hi = sorted((rx, ry))
        parent[hi] = lo

    for i, a in enumerate(ordered):
        for b in ordered[i + 1 :]:
            if similarity(a, b) >= threshold:
                union(a.asset_id, b.asset_id)

    grouped: dict[str, list[str]] = {}
    for a in ordered:
        grouped.setdefault(find(a.asset_id), []).append(a.asset_id)
    return tuple(
        Cluster(key=key, members=tuple(sorted(members)))
        for key, members in sorted(grouped.items())
    )


def cluster_of(clusters: tuple[Cluster, ...], asset_id: str) -> str:
    for c in clusters:
        if asset_id in c.members:
            return c.key
    raise KeyError(asset_id)
