"""Normalization: decode, bake orientation, flatten, clamp, fingerprint."""

from __future__ import annotations

import io

import pytest
from PIL import Image

from pfs_ingest import (
    ImageTooLarge,
    ImageTooSmall,
    NormalizeConfig,
    UnreadableImage,
    asset_id_for,
    decode,
    normalize,
    read_orientation_tag,
    sha256_hex,
)
from pfs_ingest.fakes import synth_photo
from pfs_ingest.models import RawAsset
from pfs_ingest.normalize import extension_for, fit_within, to_rgb

from .conftest import SMALL_CONFIG, TINY, as_raw, norm, rotated_raw


def test_asset_id_is_derived_from_content() -> None:
    """Deterministic ids: re-running ingest on the same drop must not move any downstream
    idempotency key."""
    digest = sha256_hex(b"photo")
    assert asset_id_for(digest) == asset_id_for(digest)
    assert asset_id_for(digest).startswith("a_")
    assert asset_id_for(digest) != asset_id_for(sha256_hex(b"other"))


def test_decode_rejects_non_images() -> None:
    with pytest.raises(UnreadableImage):
        decode(b"Sia - Unstoppable.mp3 contents")


def test_decode_rejects_an_oversized_payload_before_decoding() -> None:
    with pytest.raises(ImageTooLarge):
        decode(b"x" * 64, config=NormalizeConfig(max_payload_bytes=32))


def test_extension_prefers_the_decoders_answer() -> None:
    buffer = io.BytesIO()
    synth_photo((32, 32)).save(buffer, format="JPEG")
    buffer.seek(0)
    with Image.open(buffer) as image:
        assert extension_for(image, "misnamed.png") == "jpg"


def test_extension_falls_back_to_the_filename() -> None:
    assert extension_for(synth_photo((8, 8)), "photo.HEIC") == "heic"
    assert extension_for(synth_photo((8, 8)), "no-extension") == "bin"


def test_to_rgb_flattens_transparency_onto_white() -> None:
    """White, because the reference end card was built with `-background white`."""
    rgba = Image.new("RGBA", (4, 4), (255, 0, 0, 0))
    assert to_rgb(rgba).getpixel((0, 0)) == (255, 255, 255)
    assert to_rgb(Image.new("L", (4, 4), 128)).mode == "RGB"


def test_fit_within_downscales_but_never_upscales() -> None:
    assert fit_within(synth_photo((800, 400)), 400).size == (400, 200)
    assert fit_within(synth_photo((100, 50)), 400).size == (100, 50)


def test_normalize_bakes_the_orientation_into_the_pixels() -> None:
    """The reference case: the record keeps the flag, the image no longer needs it."""
    upright = synth_photo((144, 192), seed=8)
    result = normalize(rotated_raw(upright), config=SMALL_CONFIG)
    assert result.asset.exif_orientation == 6
    assert result.asset.size == (144, 192), "displayed dimensions, not stored"
    assert (result.asset.raw_width, result.asset.raw_height) == (192, 144)
    assert read_orientation_tag(result.raw_data) == 6, "the original keeps its flag"


def test_normalize_hashes_the_corrected_image_so_a_sideways_twin_dedupes() -> None:
    """The phash is taken after correction. Otherwise the same photo, one copy rotated by a
    flag, reads as two different pictures and both survive dedupe."""
    upright = synth_photo(TINY, seed=9)
    straight = norm(upright, "straight.png")
    flagged = normalize(rotated_raw(upright, "flagged.jpg"), config=SMALL_CONFIG)
    assert straight.asset.phash == flagged.asset.phash


def test_normalize_clamps_the_working_copy() -> None:
    result = normalize(
        as_raw(synth_photo((600, 400)), "big.png"),
        config=NormalizeConfig(min_side_px=64, max_side_px=300),
    )
    assert result.asset.size == (300, 200)


def test_normalize_rejects_an_image_below_the_floor() -> None:
    with pytest.raises(ImageTooSmall):
        normalize(as_raw(synth_photo((200, 150)), "tiny.png"), config=NormalizeConfig())


def test_normalize_accepts_the_smallest_photo_the_reference_project_used() -> None:
    """image83 was 500x667 and upscaled 5.1x to 2K — acceptable, so the floor must not
    exclude it."""
    result = normalize(as_raw(synth_photo((500, 667)), "image83.png"))
    assert result.asset.size == (500, 667)


def test_normalize_carries_the_source_through() -> None:
    data = as_raw(synth_photo(TINY), "x.png").data
    raw = RawAsset(
        filename="x.png", sha256=sha256_hex(data), data=data, source="drive:abc123"
    )
    assert normalize(raw, config=SMALL_CONFIG).asset.source == "drive:abc123"
