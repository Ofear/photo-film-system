"""Ranking, which only ever runs on photos policy already allowed."""

from __future__ import annotations

from pfs_analysis.ranking import (
    PEOPLE_SATURATION,
    W_AESTHETIC,
    W_FACES,
    W_PEOPLE,
    W_QUALITY,
    W_TONE,
    photo_score,
    rank,
    score_breakdown,
)
from pfs_analysis.schema import normalize_analysis

from .corpus import RAW_CORPUS


def _a(asset_id: str):
    return normalize_analysis(RAW_CORPUS[asset_id], asset_id=asset_id, analyzer_id="fake")


def _made(**raw: object):
    return normalize_analysis({"tone": "neutral", **raw}, asset_id="x", analyzer_id="v")


def test_weights_sum_to_one() -> None:
    assert W_QUALITY + W_AESTHETIC + W_FACES + W_PEOPLE + W_TONE == 1.0


def test_a_perfect_photo_scores_one() -> None:
    best = _made(
        tone="celebratory",
        quality_score=1.0,
        aesthetic_score=1.0,
        faces_visible=True,
        people_count=PEOPLE_SATURATION,
    )
    assert photo_score(best) == 1.0


def test_an_empty_analysis_scores_zero() -> None:
    assert photo_score(normalize_analysis({}, asset_id="x", analyzer_id="v")) == 0.0


def test_a_visible_face_outranks_a_slightly_sharper_back_of_a_head() -> None:
    """A colleague recognising themselves is the point of the film."""
    with_face = _made(quality_score=0.7, aesthetic_score=0.7, faces_visible=True, people_count=2)
    sharper = _made(quality_score=0.85, aesthetic_score=0.85, faces_visible=False, people_count=2)
    assert photo_score(with_face) > photo_score(sharper)


def test_people_score_saturates() -> None:
    four = _made(people_count=PEOPLE_SATURATION)
    forty = _made(people_count=PEOPLE_SATURATION * 10)
    assert photo_score(four) == photo_score(forty)


def test_celebratory_tone_earns_a_small_bonus_only() -> None:
    """Tone's job is exclusion, not ranking; it must not be able to lift a bad photo over a
    good one."""
    celebratory_but_poor = _made(tone="celebratory", quality_score=0.2, aesthetic_score=0.2)
    neutral_but_good = _made(tone="neutral", quality_score=0.9, aesthetic_score=0.9)
    assert photo_score(neutral_but_good) > photo_score(celebratory_but_poor)


def test_breakdown_components_add_up_to_the_total() -> None:
    b = score_breakdown(_a("image113"))
    assert round(b.quality + b.aesthetic + b.faces + b.people + b.tone, 6) == b.total
    assert b.asset_id == "image113"


def test_rank_is_best_first() -> None:
    ranked = rank([_a("image22"), _a("image113"), _a("image78")])
    assert [a.asset_id for a in ranked] == ["image113", "image78", "image22"]


def test_ties_break_on_asset_id_not_input_order() -> None:
    a = normalize_analysis({"quality_score": 0.5}, asset_id="image9", analyzer_id="v")
    b = normalize_analysis({"quality_score": 0.5}, asset_id="image8", analyzer_id="v")
    assert [x.asset_id for x in rank([a, b])] == ["image8", "image9"]
    assert [x.asset_id for x in rank([b, a])] == ["image8", "image9"]


def test_scores_are_rounded_for_stable_ordering() -> None:
    a = _made(quality_score=1 / 3)
    assert len(str(photo_score(a)).split(".")[-1]) <= 6
