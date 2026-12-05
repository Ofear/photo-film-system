"""Feature sources: parsing vision payloads and getting the coordinate space right."""

from __future__ import annotations

from pathlib import Path

from pfs_contracts.fakes import FakeVisionProvider
from pfs_ingest import (
    AnchorFeature,
    Box,
    FeatureKind,
    StaticFeatureSource,
    VisionFeatureSource,
    normalize,
    parse_box,
)
from pfs_ingest.fakes import synth_photo

from .conftest import SMALL_CONFIG, TINY, TINY_PORTRAIT, norm, rotated_raw


def test_parse_box_accepts_xywh_lists() -> None:
    assert parse_box([10, 20, 30, 40], (100, 100)) == Box(x=10, y=20, w=30, h=40)


def test_parse_box_accepts_mappings_in_both_conventions() -> None:
    assert parse_box({"x": 1, "y": 2, "w": 3, "h": 4}, (100, 100)) == Box(x=1, y=2, w=3, h=4)
    assert parse_box({"x": 1, "y": 2, "width": 3, "height": 4}, (100, 100)) == Box(
        x=1, y=2, w=3, h=4
    )
    assert parse_box({"x0": 10, "y0": 20, "x1": 40, "y1": 60}, (100, 100)) == Box(
        x=10, y=20, w=30, h=40
    )
    assert parse_box({"left": 10, "top": 20, "right": 40, "bottom": 60}, (100, 100)) == Box(
        x=10, y=20, w=30, h=40
    )


def test_parse_box_scales_fractional_coordinates() -> None:
    assert parse_box([0.25, 0.5, 0.25, 0.25], (400, 200)) == Box(x=100, y=100, w=100, h=50)


def test_parse_box_unwraps_a_nested_box_field() -> None:
    assert parse_box({"text": "SHANA TOVA", "box": [1, 2, 3, 4]}, (100, 100)) == Box(
        x=1, y=2, w=3, h=4
    )
    assert parse_box({"bbox": [1, 2, 3, 4]}, (100, 100)) == Box(x=1, y=2, w=3, h=4)


def test_parse_box_returns_none_rather_than_losing_the_photo() -> None:
    """One unparseable box must not cost the whole picture. It becomes an unverifiable
    feature, which verification reports."""
    assert parse_box("not a box", (100, 100)) is None
    assert parse_box([1, 2, 3], (100, 100)) is None
    assert parse_box({"x": "a", "y": "b", "w": "c", "h": "d"}, (100, 100)) is None
    assert parse_box([0, 0, 0, 0], (100, 100)) is None


def test_static_source_matches_on_asset_id_filename_or_stem() -> None:
    item = norm(synth_photo(TINY), "image47.jpg")
    expected = (AnchorFeature(kind=FeatureKind.FACE, box=Box(x=1, y=1, w=10, h=10)),)
    assert StaticFeatureSource(by_key={"image47": expected}).features(item) == expected
    assert StaticFeatureSource(by_key={"image47.jpg": expected}).features(item) == expected
    assert StaticFeatureSource(by_key={item.asset.asset_id: expected}).features(item) == expected


def test_static_source_falls_back_to_its_default() -> None:
    item = norm(synth_photo(TINY), "unknown.png")
    assert StaticFeatureSource().features(item) == ()


def test_vision_source_reads_faces_and_text_from_the_provider(tmp_path: Path) -> None:
    item = norm(synth_photo((240, 180)), "photo.png")
    provider = FakeVisionProvider(
        analyses={
            item.asset.asset_id: {
                "face_boxes": [[100, 120, 90, 90]],
                "on_image_text": [{"text": "SHANA TOVA", "box": [400, 500, 200, 40]}],
            }
        }
    )
    features = VisionFeatureSource(provider=provider, scratch_dir=tmp_path).features(item)
    assert [f.kind for f in features] == [FeatureKind.FACE, FeatureKind.TEXT]
    assert features[0].box == Box(x=100, y=120, w=90, h=90)
    assert features[1].label.endswith("SHANA TOVA")
    assert features[1].weight > features[0].weight, "text outranks a face"


def test_vision_source_keeps_a_bare_text_string_without_geometry(tmp_path: Path) -> None:
    """`FakeVisionProvider`'s default payload lists text as plain strings. That must arrive as
    a feature with no box — an unverifiable claim, not a silent pass."""
    item = norm(synth_photo((240, 180)), "photo.png")
    provider = FakeVisionProvider(
        analyses={item.asset.asset_id: {"on_image_text": ["DAIRYCO"], "face_boxes": []}}
    )
    (feature,) = VisionFeatureSource(provider=provider, scratch_dir=tmp_path).features(item)
    assert feature.kind is FeatureKind.TEXT
    assert feature.box is None
    assert "DAIRYCO" in feature.label


def test_vision_source_skips_an_unparseable_face_box(tmp_path: Path) -> None:
    item = norm(synth_photo((240, 180)), "photo.png")
    provider = FakeVisionProvider(
        analyses={item.asset.asset_id: {"face_boxes": ["garbage", [10, 10, 20, 20]]}}
    )
    features = VisionFeatureSource(provider=provider, scratch_dir=tmp_path).features(item)
    assert len(features) == 1
    assert features[0].box == Box(x=10, y=10, w=20, h=20)


def test_vision_source_maps_stored_coordinates_through_the_orientation(tmp_path: Path) -> None:
    """A detector handed the raw file reports boxes against the stored pixels. For
    `Orientation=6` those are rotated 90 degrees from what anyone sees, and using them
    unmapped puts the crop around empty sky."""
    upright = synth_photo(TINY_PORTRAIT, seed=40)
    item = normalize(rotated_raw(upright, "image48.jpeg"), config=SMALL_CONFIG)
    # Stored is 192x144; a face at stored (25, 15) maps to displayed x = 144 - 15 - 50.
    provider = FakeVisionProvider(
        analyses={item.asset.asset_id: {"face_boxes": [[25, 15, 50, 50]]}}
    )
    source = VisionFeatureSource(
        provider=provider, scratch_dir=tmp_path, coordinate_space="stored"
    )
    (mapped,) = source.features(item)
    assert mapped.box == Box(x=79, y=25, w=50, h=50)

    unmapped = VisionFeatureSource(provider=provider, scratch_dir=tmp_path).features(item)
    assert unmapped[0].box == Box(x=25, y=15, w=50, h=50)


def test_vision_source_writes_a_scratch_file_with_no_orientation_flag(tmp_path: Path) -> None:
    upright = synth_photo(TINY_PORTRAIT, seed=41)
    item = normalize(rotated_raw(upright, "image48.jpeg"), config=SMALL_CONFIG)
    provider = FakeVisionProvider()
    VisionFeatureSource(provider=provider, scratch_dir=tmp_path).features(item)
    written = tmp_path / f"{item.asset.asset_id}.png"
    from pfs_ingest import read_orientation_tag

    assert read_orientation_tag(written.read_bytes()) == 1


def test_vision_source_parses_a_payload_without_a_provider_call() -> None:
    item = norm(synth_photo((240, 180)), "photo.png")
    source = VisionFeatureSource(provider=FakeVisionProvider())
    features = source.parse({"face_boxes": [[0.1, 0.1, 0.2, 0.2]]}, item)
    assert features[0].box == Box(x=24, y=18, w=48, h=36)
