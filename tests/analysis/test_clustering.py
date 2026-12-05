"""Near-duplicate grouping. The failure to avoid is a film that shows one table."""

from __future__ import annotations

import pytest

from pfs_analysis.clustering import (
    DUPLICATE_THRESHOLD,
    cluster,
    cluster_of,
    feature_tokens,
    similarity,
)
from pfs_analysis.schema import normalize_analysis

from .corpus import EXPECTED_CLUSTER_COUNT, RAW_CORPUS, USABLE_IDS


def _a(asset_id: str):
    return normalize_analysis(RAW_CORPUS[asset_id], asset_id=asset_id, analyzer_id="fake")


def _allowed():
    """The pool curation actually hands to clustering.

    `USABLE_IDS` rather than `ALLOWED_RAW` since 2026-08-20: image61's unclassified tone stopped
    excluding it, so it is a moment the film can use and a cluster the count has to include.
    """
    return [_a(asset_id) for asset_id in sorted(USABLE_IDS)]


def test_identical_analyses_score_one() -> None:
    assert similarity(_a("image53"), _a("image53")) == 1.0


def test_similarity_is_symmetric() -> None:
    a, b = _a("image53"), _a("image113")
    assert similarity(a, b) == similarity(b, a)


def test_same_moment_reaches_the_threshold() -> None:
    """Three frames of the same toast."""
    assert similarity(_a("image53"), _a("image54")) >= DUPLICATE_THRESHOLD
    assert similarity(_a("image53"), _a("image55")) >= DUPLICATE_THRESHOLD


def test_same_place_different_activity_stays_apart() -> None:
    """The picnic and the dancing are both on the lawn and are not the same shot."""
    assert similarity(_a("image65"), _a("image113")) < DUPLICATE_THRESHOLD


def test_different_settings_stay_apart() -> None:
    assert similarity(_a("image53"), _a("image34")) < DUPLICATE_THRESHOLD


def test_setting_and_activity_alone_are_enough() -> None:
    """0.45 + 0.25 == the threshold exactly: same room, same activity, no shared objects is
    still the same moment."""
    a = normalize_analysis(
        {"setting": "office", "activity": "cutting a cake", "objects": ["x"]},
        asset_id="a",
        analyzer_id="v",
    )
    b = normalize_analysis(
        {"setting": "office", "activity": "cutting a cake", "objects": ["y"]},
        asset_id="b",
        analyzer_id="v",
    )
    assert similarity(a, b) == DUPLICATE_THRESHOLD
    assert len(cluster([a, b])) == 1


def test_feature_tokens_exclude_people_descriptors() -> None:
    """Clothing wording drifts between frames of the same person and would depress the score
    for true duplicates."""
    tokens = feature_tokens(_a("image53"))
    assert "glasses" in tokens
    assert "basketball" not in tokens


def test_feature_tokens_include_on_image_text() -> None:
    assert "shana" in feature_tokens(_a("image147"))


def test_clusters_match_the_corpus_moments() -> None:
    clusters = cluster(_allowed())
    assert len(clusters) == EXPECTED_CLUSTER_COUNT
    members = {c.key: c.members for c in clusters}
    assert members["image53"] == ("image53", "image54", "image55")
    assert members["image34"] == ("image34", "image36", "image37")
    assert members["image78"] == ("image78", "image79", "image80")
    assert members["image65"] == ("image65", "image66")
    assert members["image113"] == ("image113",)
    # The tenth: a long restaurant table, same room as the toast but a different moment.
    assert members["image61"] == ("image61",)


def test_every_photo_lands_in_exactly_one_cluster() -> None:
    allowed = _allowed()
    clusters = cluster(allowed)
    seen = [pid for c in clusters for pid in c.members]
    assert sorted(seen) == sorted(a.asset_id for a in allowed)
    assert len(seen) == len(set(seen))


def test_cluster_key_is_the_lowest_member_id() -> None:
    for c in cluster(_allowed()):
        assert c.key == min(c.members)


def test_clustering_is_order_independent() -> None:
    allowed = _allowed()
    assert cluster(allowed) == cluster(list(reversed(allowed)))


def test_a_lower_threshold_merges_more() -> None:
    loose = cluster(_allowed(), threshold=0.4)
    assert len(loose) < EXPECTED_CLUSTER_COUNT


def test_a_threshold_above_one_makes_every_photo_its_own_cluster() -> None:
    allowed = _allowed()
    assert len(cluster(allowed, threshold=1.01)) == len(allowed)


def test_cluster_of_finds_the_owner_and_raises_otherwise() -> None:
    clusters = cluster(_allowed())
    assert cluster_of(clusters, "image54") == "image53"
    with pytest.raises(KeyError):
        cluster_of(clusters, "image139")  # excluded photos are never clustered


def test_empty_corpus_clusters_to_nothing() -> None:
    assert cluster([]) == ()


def test_len_reports_member_count() -> None:
    biggest = max(cluster(_allowed()), key=len)
    assert len(biggest) == 3
