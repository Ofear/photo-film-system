"""EXIF orientation: the flag, the pixels, and the coordinate mapping.

Every assertion here is about the reference bug. `image48.jpeg` declared `Orientation=6` and
produced a sideways clip; the follow-on trap was that an intermediate write carries the flag
along, so a second reader rotates a second time.
"""

from __future__ import annotations

import io

import pytest
from PIL import Image

from pfs_ingest import (
    ORIENTATION_TAG,
    apply_orientation,
    displayed_size,
    encode_png,
    map_box,
    map_point,
    read_orientation,
    read_orientation_tag,
    strip_exif,
)
from pfs_ingest.fakes import synth_photo
from pfs_ingest.models import Box

from .conftest import (
    REFERENCE_ROTATED_JPEG,
    exif_jpeg,
    half_means,
    requires_corpus,
    sided_image,
)


def test_read_orientation_defaults_to_one_without_exif() -> None:
    assert read_orientation(synth_photo((64, 64))) == 1


def test_read_orientation_reads_the_declared_flag() -> None:
    data = exif_jpeg(synth_photo((64, 48)), 6)
    with Image.open(io.BytesIO(data)) as image:
        assert read_orientation(image) == 6


def test_read_orientation_treats_an_out_of_range_flag_as_normal() -> None:
    """A corrupt flag must not cost a photo — there is simply nothing to correct."""
    image = synth_photo((32, 32))
    exif = Image.Exif()
    exif[ORIENTATION_TAG] = 99
    image.info["exif"] = exif.tobytes()
    assert read_orientation(image) == 1


@pytest.mark.parametrize(
    ("orientation", "swaps"),
    [(1, False), (2, False), (3, False), (4, False), (5, True), (6, True), (7, True), (8, True)],
)
def test_apply_orientation_swaps_axes_for_the_rotating_flags(orientation: int, swaps: bool) -> None:
    data = exif_jpeg(synth_photo((80, 40)), orientation)
    with Image.open(io.BytesIO(data)) as stored:
        stored.load()
        corrected, applied = apply_orientation(stored)
    assert applied == orientation
    assert corrected.size == ((40, 80) if swaps else (80, 40))
    assert displayed_size((80, 40), orientation) == corrected.size


def test_apply_orientation_is_idempotent() -> None:
    """The second call must be a no-op: this is what makes a mid-pipeline re-read safe."""
    data = exif_jpeg(synth_photo((80, 40)), 6)
    with Image.open(io.BytesIO(data)) as stored:
        stored.load()
        once, _ = apply_orientation(stored)
    twice, applied = apply_orientation(once)
    assert applied == 1
    assert twice.size == once.size == (40, 80)


def test_orientation_six_turns_the_pixels_the_right_way() -> None:
    """Direction, not just shape. A 90-degree error in *either* direction yields the same
    dimensions, so the only thing that separates a correct rotation from a backwards one is an
    asymmetric picture: red on the left half, blue on the right, and red must stay on the left.
    """
    upright = sided_image()
    stored = upright.transpose(Image.Transpose.ROTATE_90)
    data = exif_jpeg(stored, 6)

    with Image.open(io.BytesIO(data)) as opened:
        opened.load()
        corrected, applied = apply_orientation(opened)

    assert applied == 6
    assert corrected.size == upright.size
    (left_red, left_blue), (right_red, right_blue) = half_means(corrected)
    assert left_red > right_red, "the red half turned the wrong way"
    assert left_blue < right_blue
    assert left_red > left_blue and right_blue > right_red


def test_strip_exif_removes_the_block_so_no_writer_can_carry_it() -> None:
    data = exif_jpeg(synth_photo((32, 32)), 6)
    with Image.open(io.BytesIO(data)) as image:
        image.load()
        assert "exif" in image.info
        assert "exif" not in strip_exif(image).info


def test_a_naive_png_write_carries_the_flag_with_unrotated_pixels() -> None:
    """The trap, demonstrated. Measured with Pillow 12.3: PNG keeps `Orientation=6` in an eXIf
    chunk while the pixels stay sideways, so the next reader rotates what was never rotated."""
    data = exif_jpeg(synth_photo((80, 40)), 6)
    with Image.open(io.BytesIO(data)) as stored:
        stored.load()
        naive = io.BytesIO()
        stored.save(naive, format="PNG", exif=stored.info["exif"])
    assert read_orientation_tag(naive.getvalue()) == 6


def test_encode_png_writes_no_orientation_tag() -> None:
    """The fix: every artifact goes out through `encode_png`."""
    data = exif_jpeg(synth_photo((80, 40)), 6)
    with Image.open(io.BytesIO(data)) as stored:
        stored.load()
        corrected, _ = apply_orientation(stored)
    assert read_orientation_tag(encode_png(corrected)) == 1


def test_map_point_matches_the_pixels_for_orientation_six() -> None:
    """Orientation 6 rotates 90 degrees clockwise: stored top-left lands top-right."""
    assert map_point((0, 0), (2000, 1500), 6) == (1500, 0)
    assert map_point((2000, 1500), (2000, 1500), 6) == (0, 2000)


def test_map_box_finds_the_mark_where_the_pixels_put_it() -> None:
    """The mapping is verified against real pixels, not against itself: a white square is
    placed in the stored image and located again after the flag is baked in."""
    stored_box = Box(x=100, y=60, w=80, h=40)
    stored = Image.new("RGB", (400, 300), (0, 0, 0))
    stored.paste(
        Image.new("RGB", (stored_box.w, stored_box.h), (255, 255, 255)),
        (stored_box.x, stored_box.y),
    )
    for orientation in (1, 2, 3, 4, 5, 6, 7, 8):
        data = exif_jpeg(stored, orientation)
        with Image.open(io.BytesIO(data)) as opened:
            opened.load()
            shown, _ = apply_orientation(opened)
        expected = map_box(stored_box, (400, 300), orientation)
        crop = shown.crop((expected.x, expected.y, expected.right, expected.bottom))
        extrema = crop.convert("L").getextrema()
        assert extrema[0] > 200, f"orientation {orientation}: mark is not where map_box says"


def test_identity_orientation_leaves_geometry_alone() -> None:
    box = Box(x=5, y=7, w=11, h=13)
    assert map_box(box, (100, 100), 1) == box


@requires_corpus
def test_reference_image48_is_the_documented_orientation_six_case() -> None:
    """The real file, not a synthetic stand-in: stored 2000x1500, displayed 1500x2000."""
    data = REFERENCE_ROTATED_JPEG.read_bytes()
    with Image.open(io.BytesIO(data)) as stored:
        stored.load()
        assert stored.size == (2000, 1500)
        assert read_orientation(stored) == 6
        corrected, _ = apply_orientation(stored)
    assert corrected.size == (1500, 2000)
