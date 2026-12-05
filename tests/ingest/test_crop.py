"""Face-aware crop planning."""

from __future__ import annotations

import pytest

from pfs_ingest import (
    ANCHOR_16X9,
    AnchorFeature,
    AnchorFormat,
    Box,
    CropImpossible,
    apply_plan_to_feature,
    max_ratio_box,
    plan_crop,
)
from pfs_ingest.crop import label_features


def face(x: int, y: int, w: int = 200, h: int = 200, **kwargs: object) -> AnchorFeature:
    return AnchorFeature(kind="face", box=Box(x=x, y=y, w=w, h=h), **kwargs)  # type: ignore[arg-type]


def text(x: int, y: int, w: int = 400, h: int = 80, **kwargs: object) -> AnchorFeature:
    return AnchorFeature(kind="text", box=Box(x=x, y=y, w=w, h=h), **kwargs)  # type: ignore[arg-type]


def test_max_ratio_box_leaves_the_short_axis_free() -> None:
    assert max_ratio_box((1500, 2000), 16 / 9) == (1500, 844, "y")
    assert max_ratio_box((4000, 1000), 16 / 9) == (1778, 1000, "x")
    assert max_ratio_box((2560, 1440), 16 / 9) == (2560, 1440, "none")


def test_max_ratio_box_matches_the_recorded_reference_crop_shape() -> None:
    """image48, once rotated upright, is 1500x2000 and the human crop was 1500x844+0+400 —
    the same full-width shape this planner derives."""
    assert max_ratio_box((1500, 2000), 16 / 9)[:2] == (1500, 844)


def test_max_ratio_box_rejects_a_degenerate_source() -> None:
    with pytest.raises(CropImpossible):
        max_ratio_box((0, 100), 16 / 9)


def test_labels_are_stable_and_unique_per_kind() -> None:
    labelled = label_features([face(0, 0), text(0, 0), face(10, 10, label="hero")])
    assert [label for label, _ in labelled] == ["face#0", "text#0", "hero"]


def test_no_features_gives_a_centred_crop() -> None:
    """Matches `-gravity center`, which is what a photo with nothing to protect should get."""
    plan = plan_crop((1000, 2000), fmt=ANCHOR_16X9)
    assert plan.free_axis == "y"
    assert plan.box.h == 562
    assert plan.box.y == (2000 - 562) // 2


def test_the_crop_follows_the_face_rather_than_the_centre() -> None:
    plan = plan_crop((1000, 2000), [face(400, 120, 200, 200)], fmt=ANCHOR_16X9)
    assert plan.kept == ("face#0",)
    assert plan.box.y < (2000 - plan.box.h) // 2, "crop did not move up to the face"
    assert plan.box.contains(Box(x=400, y=120, w=200, h=200))


def test_a_crop_keeping_every_face_reports_nothing_lost() -> None:
    plan = plan_crop(
        (2000, 1500), [face(200, 700, 150, 150), face(1500, 750, 150, 150)], fmt=ANCHOR_16X9
    )
    assert plan.lost == ()
    assert set(plan.kept) == {"face#0", "face#1"}


def test_an_impossible_ratio_names_what_it_dropped() -> None:
    """The `image47` trade-off: face or tray, not both. The loser is named, not hidden."""
    plan = plan_crop(
        (1000, 3000),
        [face(400, 100, 200, 200, weight=5.0), face(400, 2700, 200, 200)],
        fmt=ANCHOR_16X9,
    )
    assert plan.kept == ("face#0",), "the heavier face should win"
    assert plan.lost == ("face#1",)


def test_text_is_weighted_above_a_face_when_both_are_required() -> None:
    """Clipped text is corruption; a face out of frame is only a composition loss."""
    plan = plan_crop(
        (1000, 2400),
        [face(400, 2100, 200, 200), text(100, 200, 800, 100, weight=2.0)],
        fmt=ANCHOR_16X9,
    )
    assert "text#0" in plan.kept
    assert plan.lost == ("face#0",)


def test_text_gets_a_margin_that_a_face_does_not() -> None:
    """A text box flush against the crop edge is treated as clipped."""
    flush_text = plan_crop((1000, 1000), [text(0, 500, 1000, 100)], fmt=ANCHOR_16X9)
    assert flush_text.lost == ("text#0",), "text touching the left edge should not count as kept"
    flush_face = plan_crop((1000, 1000), [face(0, 500, 200, 100)], fmt=ANCHOR_16X9)
    assert flush_face.kept == ("face#0",)


def test_upscale_factor_is_recorded() -> None:
    """image83 was 500px wide and went to 2K: 5.1x, which was fine because the arrival was
    still moving. It is recorded so QC can judge that on the clip."""
    plan = plan_crop((500, 667), fmt=ANCHOR_16X9)
    assert plan.upscale_factor == pytest.approx(5.12, abs=0.01)


def test_plan_is_reproducible() -> None:
    features = [face(400, 300), text(100, 900, 300, 60)]
    assert plan_crop((1200, 1600), features, fmt=ANCHOR_16X9) == plan_crop(
        (1200, 1600), features, fmt=ANCHOR_16X9
    )


def test_features_without_geometry_do_not_affect_the_plan() -> None:
    blind = AnchorFeature(kind="text", label="SHANA TOVA")  # type: ignore[arg-type]
    assert plan_crop((1000, 2000), [blind], fmt=ANCHOR_16X9) == plan_crop(
        (1000, 2000), fmt=ANCHOR_16X9
    )


def test_apply_plan_maps_a_feature_into_anchor_coordinates() -> None:
    fmt = AnchorFormat(width=1600, height=900, name="16x9")
    plan = plan_crop((1000, 2000), [face(400, 800, 200, 200)], fmt=fmt)
    mapped = apply_plan_to_feature(face(400, 800, 200, 200), plan, fmt)
    assert mapped.box is not None
    scale = fmt.width / plan.box.w
    assert mapped.box.x == round(400 * scale)
    assert mapped.box.y == round((800 - plan.box.y) * scale)


def test_apply_plan_drops_geometry_for_a_feature_outside_the_crop() -> None:
    plan = plan_crop((1000, 3000), [face(400, 100, 200, 200, weight=5.0)], fmt=ANCHOR_16X9)
    outside = apply_plan_to_feature(face(400, 2700, 200, 200), plan, ANCHOR_16X9)
    assert outside.box is None, "a feature outside the crop has no honest anchor geometry"


def test_apply_plan_leaves_a_geometry_less_feature_alone() -> None:
    blind = AnchorFeature(kind="text", label="unlocated")  # type: ignore[arg-type]
    plan = plan_crop((1000, 2000), fmt=ANCHOR_16X9)
    assert apply_plan_to_feature(blind, plan, ANCHOR_16X9) is blind
