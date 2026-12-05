"""Shared ingest fixtures.

Real photos are read from the reference corpus where a test needs real content (dedupe
thresholds, the actual `Orientation=6` JPEG). Everything else is synthesized, so the suite
runs anywhere and copies no large files into the repo.
"""

from __future__ import annotations

import io
import os
from pathlib import Path

import pytest
from PIL import Image

from pfs_contracts.fakes import FakeStorage
from pfs_ingest import (
    ANCHOR_16X9,
    AnchorBuilder,
    AnchorFormat,
    IngestPipeline,
    KeySpace,
    NormalizeConfig,
    RawAsset,
    normalize,
    sha256_hex,
)
from pfs_ingest.fakes import synth_photo

#: The reference corpus root. Read-only, outside the repo, and absent on a clean checkout —
#: tests that use it skip rather than fail, so the suite is never red for a missing fixture.
#: Overridable so the suite is not tied to one machine; same env var as `tests/qc`, so one
#: setting points the whole repo at the same corpus.
CORPUS = Path(
    os.environ.get(
        "PFS_FIXTURES",
        Path(__file__).resolve().parents[2] / "corpus",
    )
)
FIXTURE_ANCHORS = CORPUS / "fixtures" / "anchors"

#: The original deck photos, a sibling of the corpus rather than part of it, hence its own
#: override. `REFERENCE_ROTATED_JPEG` is the file that produced the sideways clip: stored
#: 2000x1500 with Orientation=6.
SOURCE_PHOTOS = Path(
    os.environ.get(
        "PFS_SOURCE_PHOTOS",
        Path(__file__).resolve().parents[2] / "corpus-photos",
    )
)
REFERENCE_ROTATED_JPEG = SOURCE_PHOTOS / "image48.jpeg"

corpus_available = FIXTURE_ANCHORS.is_dir() and REFERENCE_ROTATED_JPEG.exists()


#: A real 16:9 at 1/4 scale, used by every test whose subject is a *property* (does the crop
#: follow the face, is the flag gone, is the text whole) rather than the shipping resolution.
#: Measured: a 2560x1440 PNG encode costs 708ms against 94ms at this size, and PNG encoding is
#: where this suite's whole runtime lived. The properties are scale-invariant; the shipping
#: resolution is asserted by the `fixtures` tier, on the real format and the real corpus.
SMALL_16X9 = AnchorFormat(width=640, height=360, name="16x9")

#: Matching limits, so a small synthetic source is legal and cheap to normalize.
SMALL_CONFIG = NormalizeConfig(min_side_px=64, max_side_px=1024)


def pytest_configure(config: pytest.Config) -> None:
    """Register `fixtures` here rather than in `pyproject.toml`, which S2 does not own.

    Two tiers, because they cost differently and do different jobs:

    * default (unmarked) -- small synthetic images, no corpus, no external binary. Must pass
      on a bare machine, and is the tier that runs on every commit.
    * `fixtures` -- real-pixel work: the shipping 2560x1440 format, and the reference corpus.
      Slow because it is doing the thing that makes it valuable.

    Fast tier:     pytest tests/ingest -m "not fixtures"
    Corpus tier:   pytest tests/ingest -m fixtures

    The name is deliberately the *same* as S7's in `tests/qc/conftest.py`: the repo's fast
    suite runs `-m "not fixtures"`, so a locally-invented marker name would leave this
    section's slow tests running on every commit — which is exactly what happened here.
    """
    config.addinivalue_line(
        "markers",
        "fixtures: full-resolution or reference-corpus test; excluded from the per-commit tier",
    )


#: Tags a test into the slow tier. Use alone for a test that is slow but self-contained (the
#: shipping-resolution ones synthesize their own pixels and need no corpus, so they must still
#: run in the corpus tier on a machine that has no corpus).
fixtures_tier = pytest.mark.fixtures

#: Skips when the corpus is missing, so the suite stays portable.
skip_without_corpus = pytest.mark.skipif(
    not corpus_available,
    reason=f"reference corpus unavailable (looked in {CORPUS} and {SOURCE_PHOTOS})",
)

#: Both marks, for a module-level `pytestmark`. Must be a list: passing one `MarkDecorator` as
#: an argument to another makes it an *argument* rather than composing them, which silently
#: drops the skip.
CORPUS_MARKS = [fixtures_tier, skip_without_corpus]


def requires_corpus(fn):
    """Decorator form of `CORPUS_MARKS` for individual tests."""
    return fixtures_tier(skip_without_corpus(fn))


@pytest.fixture
def storage() -> FakeStorage:
    return FakeStorage()


@pytest.fixture
def keys() -> KeySpace:
    return KeySpace(tenant="t_test", project="p_test")


@pytest.fixture
def builder(storage: FakeStorage, keys: KeySpace) -> AnchorBuilder:
    return AnchorBuilder(storage=storage, keys=keys, fmt=SMALL_16X9)


@pytest.fixture
def full_builder(storage: FakeStorage, keys: KeySpace) -> AnchorBuilder:
    """The shipping format: 2560x1440. Only for tests that are about that number."""
    return AnchorBuilder(storage=storage, keys=keys, fmt=ANCHOR_16X9)


@pytest.fixture
def pipeline(storage: FakeStorage, keys: KeySpace) -> IngestPipeline:
    return IngestPipeline(storage=storage, keys=keys, fmt=SMALL_16X9, config=SMALL_CONFIG)


@pytest.fixture
def full_pipeline(storage: FakeStorage, keys: KeySpace) -> IngestPipeline:
    return IngestPipeline(storage=storage, keys=keys)


#: Default size for a synthetic test photo. PNG encoding is this suite's entire cost and it
#: scales with pixel count: 640x480 encodes in 161ms, this in 12ms. Verified at this size, the
#: perceptual-hash properties are unchanged — near-duplicates still measure 0 bits apart and
#: unrelated photos at least 26.
TINY = (192, 144)
TINY_PORTRAIT = (144, 192)


def norm(image: Image.Image, filename: str = "photo.png", *, config=SMALL_CONFIG):
    """Normalize a synthetic photo with the small-image limits.

    Tests about the *floor* itself call `normalize` directly with the production config; every
    other test is about behaviour that does not depend on the photo being large.
    """
    return normalize(as_raw(image, filename), config=config)


def as_raw(image: Image.Image, filename: str, *, fmt: str = "PNG") -> RawAsset:
    """Encode an image and wrap it as an upload."""
    buffer = io.BytesIO()
    image.save(buffer, format=fmt)
    data = buffer.getvalue()
    return RawAsset(filename=filename, sha256=sha256_hex(data), data=data)


def raw_from_path(path: Path) -> RawAsset:
    """Wrap a real file as an upload using its own bytes.

    Never re-encode a fixture to get a `RawAsset`: a 2560x1440 PNG encode costs 708ms, and
    re-encoding 12 of them was most of the reference-corpus tier's runtime for no coverage.
    """
    data = path.read_bytes()
    return RawAsset(filename=path.name, sha256=sha256_hex(data), data=data)


def exif_jpeg(image: Image.Image, orientation: int) -> bytes:
    """A JPEG whose pixels are `image` and which *declares* `orientation`.

    This is the shape of the real bug: the stored pixels are not what a viewer shows, and
    only the flag says so.
    """
    exif = Image.Exif()
    exif[274] = orientation
    buffer = io.BytesIO()
    image.convert("RGB").save(buffer, format="JPEG", exif=exif, quality=95)
    return buffer.getvalue()


def rotated_raw(
    upright: Image.Image, filename: str = "rotated.jpg", *, orientation: int = 6
) -> RawAsset:
    """An upload that *displays* as `upright` but is stored rotated with an EXIF flag.

    Orientation 6 means "rotate 90 degrees clockwise to display", so the stored pixels are the
    upright image rotated 90 degrees counter-clockwise.
    """
    stored = upright.transpose(Image.Transpose.ROTATE_90)
    data = exif_jpeg(stored, orientation)
    return RawAsset(filename=filename, sha256=sha256_hex(data), data=data)


#: The asymmetric orientation probe: 400x300 as displayed, red on the left half only, blue on
#: the right. Small enough for the fast tier and asymmetric enough to pin the rotation's
#: *direction*, which is what a shape or aspect-ratio check cannot do — a 90-degree error in
#: either direction produces an identically-shaped anchor.
SIDED_SIZE = (400, 300)
RED = (200, 30, 30)
BLUE = (30, 30, 200)


def sided_image(size: tuple[int, int] = SIDED_SIZE) -> Image.Image:
    """An upright image with `RED` on the left half and `BLUE` on the right."""
    width, height = size
    image = Image.new("RGB", size, BLUE)
    image.paste(Image.new("RGB", (width // 2, height), RED), (0, 0))
    return image


def half_means(image: Image.Image) -> tuple[tuple[float, float], tuple[float, float]]:
    """Mean red and blue channel values for the left and right halves of `image`.

    Returns `((left_red, left_blue), (right_red, right_blue))`. Comparing these locates the red
    side of `sided_image` after a round trip, so a test can say which way the pixels turned.
    """
    width, height = image.size
    rgb = image.convert("RGB")
    halves = []
    for box in ((0, 0, width // 2, height), (width // 2, 0, width, height)):
        half = rgb.crop(box)
        halves.append(
            (
                half.getchannel("R").resize((1, 1), Image.Resampling.BOX).getpixel((0, 0)),
                half.getchannel("B").resize((1, 1), Image.Resampling.BOX).getpixel((0, 0)),
            )
        )
    return halves[0], halves[1]  # type: ignore[return-value]


def portrait_with_face(
    size: tuple[int, int] = TINY_PORTRAIT, *, seed: int = 3
) -> tuple[Image.Image, tuple[int, int, int, int]]:
    """A portrait photo with one face in the upper third, plus that face's box.

    The face is placed by fraction so the same call works at any scale — the default is small
    (the shape of a 1500x2000 photo, at a fraction of the pixels) because nothing about this
    fixture depends on resolution.
    """
    width, height = size
    face = (round(width * 0.40), round(height * 0.20), round(width * 0.21), round(width * 0.21))
    return synth_photo(size, seed=seed, faces=(face,)), face
