"""Selection: roughly one photo per 7 seconds, coverage before depth, same answer twice."""

from __future__ import annotations

import pytest

from pfs_analysis.clustering import cluster_of
from pfs_analysis.curation import CurationResult, curate
from pfs_analysis.policy_port import TopicPolicyEngine
from pfs_analysis.schema import normalize_analysis
from pfs_analysis.selection import SECONDS_PER_PHOTO, select, target_count

from .corpus import (
    EXCLUDED_RAW,
    EXPECTED_CLUSTER_COUNT,
    FLAGGED_NOT_EXCLUDED,
    RAW_CORPUS,
    USABLE_IDS,
    celebration_config,
    keyword_policy,
)


def _curated(config=None) -> CurationResult:
    """Curation of the whole corpus as a *celebration film*, which is what this corpus is.

    The config argument is explicit since 2026-08-20: the tone gate is the film's, not the
    platform's, and these selection fixtures depend on which film is being made.
    """
    analyses = [
        normalize_analysis(raw, asset_id=k, analyzer_id="fake") for k, raw in RAW_CORPUS.items()
    ]
    return curate(analyses, keyword_policy(), config or celebration_config())


# -- target count -------------------------------------------------------------- #


@pytest.mark.parametrize(
    ("runtime", "expected"),
    [(7, 1), (14, 2), (63, 9), (140, 20), (1, 1), (10, 1), (11, 2), (17.5, 3)],
)
def test_target_count_is_one_photo_per_seven_seconds(runtime: float, expected: int) -> None:
    assert target_count(runtime) == expected


def test_target_count_rounds_halves_up_not_to_even() -> None:
    """`round(2.5)` is 2 in Python, which would make a 17.5s film want two photos and a 24.5s
    one want four — non-monotonic in a way nobody would ever suspect."""
    assert target_count(17.5) == 3
    assert target_count(24.5) == 4


def test_target_count_honours_a_custom_pace() -> None:
    assert target_count(60, seconds_per_photo=5) == 12


@pytest.mark.parametrize("bad", [0, -1])
def test_target_count_rejects_a_non_positive_runtime(bad: float) -> None:
    with pytest.raises(ValueError, match="runtime_s"):
        target_count(bad)


def test_target_count_rejects_a_non_positive_pace() -> None:
    with pytest.raises(ValueError, match="seconds_per_photo"):
        target_count(60, seconds_per_photo=0)


# -- selection ----------------------------------------------------------------- #


def test_selection_hits_the_target_when_enough_photos_exist() -> None:
    selection = select(_curated(), runtime_s=63)
    assert selection.target == 9
    assert len(selection.photo_ids) == 9


def test_selection_covers_distinct_clusters_before_repeating_one() -> None:
    """The failure this prevents: five frames of the same toast, and a film showing one
    table."""
    selection = select(_curated(), runtime_s=63)
    assert len(selection.clusters_covered) == len(selection.photo_ids)
    assert selection.has_near_duplicates is False
    keys = [cluster_of(selection.clusters, pid) for pid in selection.photo_ids]
    # Nine picks, nine distinct moments, out of a pool that now holds ten.
    assert len(set(keys)) == len(selection.photo_ids)
    assert len(selection.clusters) == EXPECTED_CLUSTER_COUNT


def test_a_short_film_takes_the_strongest_moments() -> None:
    selection = select(_curated(), runtime_s=21)
    assert selection.photo_ids == ("image113", "image147", "image34")


def test_seconds_are_the_unit_of_demand_not_photo_count() -> None:
    short = select(_curated(), runtime_s=21)
    long = select(_curated(), runtime_s=63)
    assert set(short.photo_ids) < set(long.photo_ids)


def test_a_second_photo_from_a_cluster_only_comes_after_every_cluster_had_one() -> None:
    selection = select(_curated(), runtime_s=140)
    first_pass = [n for n in selection.notes if n.pass_index == 0]
    assert len(first_pass) == EXPECTED_CLUSTER_COUNT
    assert selection.notes[:EXPECTED_CLUSTER_COUNT] == tuple(first_pass)
    assert selection.has_near_duplicates is True


def test_running_out_of_photos_is_reported_not_faked() -> None:
    """A 140s film wants 20 photos and the corpus holds 19 usable ones — 18 party shots plus
    the flagged-but-kept table. It was 18 before the reversal, which is the cheerful side of
    the change: a film that stops excluding on ambiguity has more to work with."""
    selection = select(_curated(), runtime_s=140)
    assert selection.target == 20
    assert set(selection.photo_ids) == USABLE_IDS
    assert len(selection.photo_ids) < selection.target


def test_no_photo_is_selected_twice() -> None:
    ids = select(_curated(), runtime_s=140).photo_ids
    assert len(ids) == len(set(ids))


def test_no_excluded_photo_can_be_selected() -> None:
    curation = _curated()
    selected = set(select(curation, runtime_s=140).photo_ids)
    assert not selected & set(curation.excluded_ids)


def test_selection_refuses_a_curation_result_that_leaked_an_excluded_photo() -> None:
    """Fail loud. An excluded photo reaching selection is an incident, not a ranking input."""
    curation = _curated()
    memorial = next(a for a in curation.excluded if a.asset_id == "image140")
    tampered = CurationResult(
        verdicts=curation.verdicts,
        allowed=(*curation.allowed, memorial),
        excluded=curation.excluded,
    )
    with pytest.raises(ValueError, match="excluded photos reached selection"):
        select(tampered, runtime_s=63)


def test_selection_is_reproducible() -> None:
    first = select(_curated(), runtime_s=63)
    second = select(_curated(), runtime_s=63)
    assert first == second


def test_selection_is_independent_of_corpus_order() -> None:
    analyses = [
        normalize_analysis(raw, asset_id=k, analyzer_id="fake") for k, raw in RAW_CORPUS.items()
    ]
    forward = select(curate(analyses, TopicPolicyEngine()), runtime_s=63)
    backward = select(curate(list(reversed(analyses)), TopicPolicyEngine()), runtime_s=63)
    assert forward.photo_ids == backward.photo_ids


def test_every_pick_is_explained_with_its_cluster_and_score() -> None:
    selection = select(_curated(), runtime_s=140)
    for note in selection.notes:
        assert note.cluster_key
        assert 0.0 <= note.score <= 1.0
        assert str(note.cluster_key) in note.reason
    repeats = [n for n in selection.notes if n.pass_index > 0]
    assert repeats
    assert all("more photos needed than distinct moments" in n.reason for n in repeats)


def test_an_empty_allowed_set_selects_nothing() -> None:
    """**Used to build the empty set out of the whole of `EXCLUDED_RAW`.** One of those photos
    (image61) is no longer excluded by anything, so the empty case is now built by excluding the
    ids the pack actually excludes — which is the honest way to test "nothing allowed" once
    "everything sensitive is excluded" has stopped being true."""
    analyses = [
        normalize_analysis(EXCLUDED_RAW[k], asset_id=k, analyzer_id="fake")
        for k in EXCLUDED_RAW
        if k not in FLAGGED_NOT_EXCLUDED
    ]
    curation = curate(analyses, keyword_policy(), celebration_config())
    assert curation.allowed == ()
    selection = select(curation, runtime_s=63)
    assert selection.photo_ids == ()
    assert selection.target == 9


def test_selection_resolves_back_to_analyses_in_pick_order() -> None:
    curation = _curated()
    selection = select(curation, runtime_s=21)
    assert [a.asset_id for a in selection.analyses(curation)] == list(selection.photo_ids)


def test_a_custom_pace_changes_the_count() -> None:
    curation = _curated()
    assert len(select(curation, runtime_s=63, seconds_per_photo=SECONDS_PER_PHOTO).photo_ids) == 9
    assert len(select(curation, runtime_s=63, seconds_per_photo=21).photo_ids) == 3


def test_a_loose_threshold_reduces_the_moments_available() -> None:
    curation = _curated()
    tight = select(curation, runtime_s=63)
    loose = select(curation, runtime_s=63, threshold=0.4)
    assert len(loose.clusters) < len(tight.clusters)
