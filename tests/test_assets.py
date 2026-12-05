"""The asset/anchor geometry contract, and the two conventions it exists to freeze.

Promoted from `pfs_ingest.models` after S2's CCR. S2 already tests the ingest *behaviour*
thoroughly (128 tests, all passing unchanged against these types). What is tested here is the
part that becomes dangerous once four sections share the vocabulary: the conventions. Both are
failure modes that produce a wrong picture rather than an exception, which is why they are pinned
here rather than left in a docstring.
"""

from __future__ import annotations

import pytest

from pfs_contracts.domain import (
    ANCHOR_16X9,
    Anchor,
    AnchorFeature,
    AnchorFormat,
    AnchorVerification,
    Box,
    CropPlan,
    FeatureKind,
    NormalizedAsset,
    Problem,
    Severity,
)


def _anchor(*features: AnchorFeature) -> Anchor:
    return Anchor(
        asset_id="a1",
        key="anchors/a1_16x9.png",
        plan=CropPlan(box=Box(x=0, y=0, w=2560, h=1440), free_axis="y"),
        phash="0" * 16,
        features=features,
    )


# --------------------------------------------------------------- convention 2: no box


def test_a_feature_with_no_geometry_is_unverifiable_not_satisfied() -> None:
    """The convention that most easily rots into a silent pass.

    An analyzer that says "there is text here" without a box has told us something we cannot
    check. Treating that as satisfied is how a clipped word ships — half a glyph reads as a
    rendering defect, and the QC table calls text corruption blocking.
    """
    named_only = AnchorFeature(kind=FeatureKind.TEXT, label="entrance sign")
    assert not named_only.verifiable

    with_box = AnchorFeature(kind=FeatureKind.TEXT, label="sign", box=Box(x=1, y=1, w=9, h=9))
    assert with_box.verifiable


def test_an_anchor_reports_its_unverifiable_features() -> None:
    """Reported, so Gate A can say so — not filtered out and forgotten."""
    anchor = _anchor(
        AnchorFeature(kind=FeatureKind.FACE, box=Box(x=10, y=10, w=100, h=100)),
        AnchorFeature(kind=FeatureKind.TEXT, label="sign"),
    )
    unverifiable = anchor.unverifiable_features
    assert [f.kind for f in unverifiable] == [FeatureKind.TEXT]


def test_dropped_by_crop_is_not_the_same_as_having_no_box() -> None:
    """Two different states that a boolean would conflate. One is a trade-off we chose and can
    explain (`image47` kept the face and lost the tray, and shipped); the other is something
    nobody can verify. Gate A has to say which."""
    chosen = AnchorFeature(
        kind=FeatureKind.FACE, box=Box(x=0, y=0, w=10, h=10), dropped_by_crop=True
    )
    unknown = AnchorFeature(kind=FeatureKind.FACE)

    assert chosen.verifiable and chosen.dropped_by_crop
    assert not unknown.verifiable and not unknown.dropped_by_crop


# ----------------------------------------------- convention 1: displayed coordinates


def test_a_normalized_asset_reports_displayed_dimensions_and_keeps_the_raw_ones() -> None:
    """Convention 1 is only checkable because both are kept.

    `width`/`height` are post-orientation, which is what a box is measured against.
    `exif_orientation` is retained to map any pre-rotation geometry and for the asset row — never
    to be re-applied. An `Orientation=6` photo swaps its axes, so raw 4032x3024 displays as
    3024x4032, and a face box in raw space would sit 90 degrees away from the face.
    """
    asset = NormalizedAsset(
        asset_id="a1",
        sha256="s",
        phash="p",
        width=3024,
        height=4032,
        raw_width=4032,
        raw_height=3024,
        exif_orientation=6,
    )
    assert asset.size == (3024, 4032)
    assert (asset.raw_width, asset.raw_height) == (4032, 3024)
    assert asset.size != (asset.raw_width, asset.raw_height), "the flag rotated the axes"


def test_scaled_survives_the_anchor_resize_without_collapsing() -> None:
    """A box scaled into a smaller space must keep at least one pixel: a zero-extent box would
    fail construction, turning a thumbnail into a crash rather than a small rectangle."""
    tiny = Box(x=0, y=0, w=1, h=1).scaled(0.01, 0.01)
    assert tiny.w >= 1 and tiny.h >= 1


# ----------------------------------------------------------------- ordinary geometry


def test_a_box_must_have_positive_extent() -> None:
    with pytest.raises(ValueError, match="positive extent"):
        Box(x=0, y=0, w=0, h=10)


def test_contains_respects_padding() -> None:
    outer = Box(x=0, y=0, w=100, h=100)
    inner = Box(x=5, y=5, w=10, h=10)
    assert outer.contains(inner)
    assert not outer.contains(inner, pad=10), "padding grows the inner box, not the outer"


def test_intersection_area_is_zero_for_disjoint_boxes() -> None:
    assert Box(x=0, y=0, w=10, h=10).intersection_area(Box(x=50, y=50, w=10, h=10)) == 0


def test_the_anchor_format_is_2k_16x9_because_hebrew_text_needs_it() -> None:
    assert ANCHOR_16X9.size == (2560, 1440)
    assert ANCHOR_16X9.ratio == pytest.approx(16 / 9)
    with pytest.raises(ValueError, match="positive"):
        AnchorFormat(width=0, height=1440)


def test_an_anchor_is_not_ok_until_it_has_been_verified() -> None:
    """`None` verification means nobody looked, which is not the same as looked-and-passed. The
    reference project's sideways clip came from trusting an intermediate image."""
    assert not _anchor().ok


def test_verification_is_blocking_only_on_blocking_problems() -> None:
    def verified(*problems: Problem) -> AnchorVerification:
        return AnchorVerification(
            asset_id="a1",
            anchor_key="k",
            size=(2560, 1440),
            orientation_tag=1,
            phash_distance=0,
            problems=problems,
        )

    assert verified().ok
    assert verified(Problem(code="soft", severity=Severity.COSMETIC, message="m")).ok
    assert not verified(Problem(code="hard", severity=Severity.BLOCKING, message="m")).ok
