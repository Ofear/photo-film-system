"""Anchor rendering and verification of the FINAL artifact.

The reference failure this guards: every intermediate looked right and the anchor was
sideways. So the negative tests here do not check that the builder is careful — they hand
verification a deliberately broken persisted file and require it to say so.
"""

from __future__ import annotations

import io

import pytest
from PIL import Image

from pfs_contracts.domain.enums import Severity
from pfs_contracts.fakes import FakeStorage
from pfs_ingest import (
    ANCHOR_16X9,
    AnchorBuilder,
    AnchorFeature,
    AnchorFormat,
    AnchorVerificationFailed,
    Box,
    KeySpace,
    encode_png,
    hamming,
    normalize,
    phash_hex,
    plan_crop,
    render_anchor,
    verify_anchor,
)
from pfs_ingest.fakes import synth_photo

from .conftest import (
    SMALL_CONFIG,
    as_raw,
    exif_jpeg,
    fixtures_tier,
    portrait_with_face,
    rotated_raw,
)

#: Scale is not the subject of these tests; the properties are scale-invariant, and this file
#: builds and verifies more anchors than any other. The shipping 2560x1440 is asserted by
#: `test_build_at_the_shipping_resolution` and the `fixtures` tier.
FMT = AnchorFormat(width=320, height=180, name="16x9")


@pytest.fixture
def builder(storage: FakeStorage, keys: KeySpace) -> AnchorBuilder:
    """Overrides the conftest fixture so this file's anchors are built at `FMT`."""
    return AnchorBuilder(storage=storage, keys=keys, fmt=FMT)


def codes(verification) -> set[str]:
    return {p.code for p in verification.problems}


def anchor_sized(seed: int) -> Image.Image:
    """A photo already at the anchor format, so no crop is involved."""
    return synth_photo(FMT.size, seed=seed)


def test_render_anchor_produces_the_exact_target_size() -> None:
    item = normalize(as_raw(synth_photo((192, 256), seed=20), "p.png"), config=SMALL_CONFIG)
    plan = plan_crop(item.asset.size, fmt=FMT)
    assert render_anchor(item.image, plan, FMT).size == FMT.size


def test_build_stores_a_verified_anchor(builder: AnchorBuilder, storage: FakeStorage) -> None:
    item = normalize(as_raw(synth_photo((256, 192), seed=21), "photo.png"), config=SMALL_CONFIG)
    anchor = builder.build(item)
    assert anchor.ok
    assert anchor.key == f"t_test/p_test/anchors/{item.asset.asset_id}_16x9.png"
    assert storage.exists(anchor.key)
    assert anchor.verification is not None
    assert anchor.verification.size == FMT.size
    assert anchor.verification.orientation_tag == 1
    assert anchor.verification.phash_distance == 0


@fixtures_tier
def test_build_at_the_shipping_resolution(
    full_builder: AnchorBuilder, storage: FakeStorage
) -> None:
    """The one place in this file that asserts the actual delivered number. Everything else
    proves a property, and properties do not care about scale."""
    item = normalize(as_raw(synth_photo((3000, 2000), seed=21), "photo.png"))
    anchor = full_builder.build(item)
    assert anchor.ok
    assert anchor.verification is not None
    assert anchor.verification.size == (2560, 1440)
    assert anchor.format == ANCHOR_16X9


def test_the_persisted_anchor_carries_no_orientation_flag(
    builder: AnchorBuilder, storage: FakeStorage
) -> None:
    """A rotated original must not leave its flag on the artifact handed to the model."""
    upright, _ = portrait_with_face()
    item = normalize(rotated_raw(upright, "image48.jpeg"), config=SMALL_CONFIG)
    anchor = builder.build(item)
    with Image.open(io.BytesIO(storage.get(anchor.key))) as persisted:
        assert persisted.size == FMT.size
        assert persisted.getexif().get(274) is None


def test_an_exif_rotated_photo_yields_the_same_anchor_as_its_upright_twin(
    builder: AnchorBuilder,
) -> None:
    """The sideways bug, measured rather than eyeballed: the anchor built from the flagged
    JPEG must be perceptually the anchor built from the already-upright image."""
    upright, box = portrait_with_face()
    feature = AnchorFeature(kind="face", box=Box(x=box[0], y=box[1], w=box[2], h=box[3]))  # type: ignore[arg-type]

    straight = builder.build(normalize(as_raw(upright, "upright.png"), config=SMALL_CONFIG), [feature])
    flagged = builder.build(normalize(rotated_raw(upright, "flagged.jpg"), config=SMALL_CONFIG), [feature])

    assert hamming(straight.phash, flagged.phash) <= 2
    assert straight.plan.box == flagged.plan.box
    assert flagged.ok and straight.ok


def test_verification_rejects_a_transposed_anchor() -> None:
    """The literal sideways artifact: right pixel count, wrong way up."""
    rendered = anchor_sized(seed=22)
    sideways = rendered.transpose(Image.Transpose.ROTATE_90)
    verification = verify_anchor(
        encode_png(sideways),
        asset_id="a_1",
        anchor_key="k",
        expected_phash=phash_hex(rendered),
        fmt=FMT,
    )
    assert not verification.ok
    assert "ANCHOR_SIDEWAYS" in codes(verification)
    assert verification.size == (FMT.height, FMT.width)


def test_verification_rejects_a_wrongly_sized_anchor() -> None:
    rendered = synth_photo((480, 270), seed=23)
    verification = verify_anchor(
        encode_png(rendered), asset_id="a_1", anchor_key="k", expected_phash=phash_hex(rendered),
        fmt=FMT,
    )
    assert "ANCHOR_SIZE_MISMATCH" in codes(verification)


def test_verification_rejects_an_anchor_carrying_an_orientation_flag() -> None:
    """Correct pixels, right size, and still broken: a reader that honours the flag rotates
    it. This is exactly what an intermediate PNG write reintroduces."""
    rendered = anchor_sized(seed=24)
    verification = verify_anchor(
        exif_jpeg(rendered, 6),
        asset_id="a_1",
        anchor_key="k",
        expected_phash=phash_hex(rendered),
        fmt=FMT,
    )
    assert "ANCHOR_ORIENTATION_FLAG" in codes(verification)
    assert verification.orientation_tag == 6


def test_verification_rejects_content_that_is_not_the_rendered_crop() -> None:
    """Catches the case a dimension check cannot: something re-rendered the anchor from the
    un-corrected source and it happens to be the right shape."""
    intended = anchor_sized(seed=25)
    other = anchor_sized(seed=26)
    verification = verify_anchor(
        encode_png(other), asset_id="a_1", anchor_key="k", expected_phash=phash_hex(intended),
        fmt=FMT,
    )
    assert codes(verification) == {"ANCHOR_CONTENT_DRIFT"}, "right shape, wrong picture"
    assert verification.phash_distance > 6


def test_verification_rejects_a_cut_face() -> None:
    rendered = anchor_sized(seed=27)
    cut = AnchorFeature(kind="face", label="face#0", box=Box(x=300, y=150, w=50, h=50))  # type: ignore[arg-type]
    verification = verify_anchor(
        encode_png(rendered),
        asset_id="a_1",
        anchor_key="k",
        expected_phash=phash_hex(rendered),
        fmt=FMT,
        features=[cut],
    )
    assert not verification.ok
    assert "FACE_CUT" in codes(verification)
    assert verification.lost == ("face#0",)


def test_verification_rejects_clipped_on_image_text() -> None:
    rendered = anchor_sized(seed=28)
    clipped = AnchorFeature(kind="text", label="text#0:SHANA TOVA", box=Box(x=2, y=88, w=75, h=11))  # type: ignore[arg-type]
    verification = verify_anchor(
        encode_png(rendered),
        asset_id="a_1",
        anchor_key="k",
        expected_phash=phash_hex(rendered),
        fmt=FMT,
        features=[clipped],
    )
    assert not verification.ok
    assert "TEXT_CLIPPED" in codes(verification)


def test_a_text_feature_without_geometry_is_reported_not_assumed_safe() -> None:
    """An analyzer that says "there is text here" without a box leaves nobody able to say the
    crop was clean. That is recorded as degrading, never silently passed."""
    rendered = anchor_sized(seed=29)
    verification = verify_anchor(
        encode_png(rendered),
        asset_id="a_1",
        anchor_key="k",
        expected_phash=phash_hex(rendered),
        fmt=FMT,
        features=[AnchorFeature(kind="text", label="unlocated")],  # type: ignore[arg-type]
    )
    assert "FEATURE_UNVERIFIABLE" in codes(verification)
    assert verification.ok, "unverifiable is degrading, not blocking"
    assert [p.severity for p in verification.problems] == [Severity.DEGRADING]


def test_a_dropped_feature_is_distinguished_from_an_unlocatable_one() -> None:
    """Both have no box in the anchor, and they mean opposite things: one is a trade-off we
    chose, the other is a claim nobody can check."""
    rendered = anchor_sized(seed=29)
    dropped_face = AnchorFeature(kind="face", label="tray-side", dropped_by_crop=True)  # type: ignore[arg-type]
    dropped_text = AnchorFeature(kind="text", label="wordmark", dropped_by_crop=True)  # type: ignore[arg-type]
    verification = verify_anchor(
        encode_png(rendered),
        asset_id="a_1",
        anchor_key="k",
        expected_phash=phash_hex(rendered),
        fmt=FMT,
        features=[dropped_face, dropped_text],
    )
    by_severity = {p.severity for p in verification.problems}
    assert codes(verification) == {"FEATURE_DROPPED"}
    assert by_severity == {Severity.DEGRADING, Severity.BLOCKING}
    assert not verification.ok, "losing required text is blocking"


def test_an_optional_feature_downgrades_to_degrading() -> None:
    rendered = anchor_sized(seed=30)
    optional = AnchorFeature(
        kind="face",  # type: ignore[arg-type]
        label="bystander",
        box=Box(x=312, y=175, w=25, h=25),
        required=False,
    )
    verification = verify_anchor(
        encode_png(rendered),
        asset_id="a_1",
        anchor_key="k",
        expected_phash=phash_hex(rendered),
        fmt=FMT,
        features=[optional],
    )
    assert verification.ok
    assert [p.severity for p in verification.problems] == [Severity.DEGRADING]


@fixtures_tier
def test_a_large_upscale_is_recorded_but_does_not_block(
    full_builder: AnchorBuilder,
) -> None:
    """image83: 500px to 2K, 5.1x, accepted because the arrival was still moving. Only
    meaningful at the shipping format — 500px into a 640px anchor is not an upscale."""
    item = normalize(as_raw(synth_photo((500, 667), seed=31), "image83.png"))
    anchor = full_builder.build(item)
    assert anchor.ok
    assert "ANCHOR_UPSCALED" in codes(anchor.verification)
    assert anchor.plan.upscale_factor > 5.0


def test_build_or_raise_is_strict(storage: FakeStorage, keys: KeySpace) -> None:
    """The chained generation worker cannot proceed on a bad anchor, so it gets a strict
    entry point. A drift budget of -1 forces the failure without a broken image."""
    builder = AnchorBuilder(storage=storage, keys=keys, fmt=FMT, max_phash_drift=-1)
    item = normalize(as_raw(synth_photo((256, 192), seed=32), "p.png"), config=SMALL_CONFIG)
    with pytest.raises(AnchorVerificationFailed):
        builder.build_or_raise(item)


def test_build_never_raises_so_a_whole_drop_can_be_surveyed(
    storage: FakeStorage, keys: KeySpace
) -> None:
    builder = AnchorBuilder(storage=storage, keys=keys, fmt=FMT, max_phash_drift=-1)
    item = normalize(as_raw(synth_photo((256, 192), seed=33), "p.png"), config=SMALL_CONFIG)
    anchor = builder.build(item)
    assert not anchor.ok, "the anchor is bad"
    assert storage.exists(anchor.key), "and still stored, so a reviewer can look at it"


def test_anchor_features_are_expressed_in_anchor_coordinates(builder: AnchorBuilder) -> None:
    upright, box = portrait_with_face()
    feature = AnchorFeature(kind="face", box=Box(x=box[0], y=box[1], w=box[2], h=box[3]))  # type: ignore[arg-type]
    anchor = builder.build(normalize(as_raw(upright, "p.png"), config=SMALL_CONFIG), [feature])
    assert anchor.features[0].box is not None
    assert anchor.features[0].box != feature.box
    frame = Box(x=0, y=0, w=FMT.width, h=FMT.height)
    assert frame.contains(anchor.features[0].box)
    assert anchor.verification is not None
    assert anchor.verification.kept == ("face#0",)
