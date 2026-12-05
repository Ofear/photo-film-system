"""Exact and perceptual identity."""

from __future__ import annotations

import io

import pytest
from PIL import Image, ImageEnhance

from pfs_ingest import hamming, phash, phash_hex, sha256_hex
from pfs_ingest.fakes import synth_photo


def test_sha256_hex_is_the_standard_digest() -> None:
    assert sha256_hex(b"") == (
        "e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855"
    )


def test_phash_hex_is_sixteen_stable_characters() -> None:
    image = synth_photo((192, 144), seed=1)
    value = phash_hex(image)
    assert len(value) == 16
    assert int(value, 16) == phash(image)
    assert value == phash_hex(image), "phash must be deterministic"


def test_phash_survives_a_resize() -> None:
    image = synth_photo((384, 288), seed=4)
    smaller = image.resize((128, 96), Image.Resampling.LANCZOS)
    assert hamming(phash(image), phash(smaller)) <= 8


def test_phash_survives_a_brightness_shift() -> None:
    """DC is excluded from the threshold precisely so this holds."""
    image = synth_photo((192, 144), seed=5)
    brighter = ImageEnhance.Brightness(image).enhance(1.25)
    assert hamming(phash(image), phash(brighter)) <= 8


def test_phash_survives_a_lossy_re_encode() -> None:
    image = synth_photo((192, 144), seed=6)
    buffer = io.BytesIO()
    image.save(buffer, format="JPEG", quality=55)
    buffer.seek(0)
    with Image.open(buffer) as lossy:
        lossy.load()
    assert hamming(phash(image), phash(lossy)) <= 8


def test_phash_separates_different_pictures() -> None:
    a = synth_photo((192, 144), seed=1)
    b = synth_photo((192, 144), seed=17)
    assert hamming(phash(a), phash(b)) > 8


def test_hamming_accepts_both_representations() -> None:
    assert hamming(0b1011, 0b1001) == 1
    assert hamming("00000000000000ff", "00000000000000f0") == 4


@pytest.mark.parametrize("side", [8, 64, 400])
def test_phash_works_at_any_size(side: int) -> None:
    assert 0 <= phash(synth_photo((side, side), seed=2)) < 2**64
