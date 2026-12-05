"""Decode, orientation-correct, EXIF-strip, fingerprint.

Everything downstream of this module works in *displayed* coordinates on an RGB image with
no EXIF. That single invariant is what makes the sideways-anchor bug unreachable rather
than merely fixed.
"""

from __future__ import annotations

import io
from dataclasses import dataclass

from PIL import Image, UnidentifiedImageError

from .errors import ImageTooLarge, ImageTooSmall, UnreadableImage
from .fingerprint import phash_hex
from .models import NormalizedAsset, RawAsset
from .orientation import ORIENTATION_TAG, apply_orientation, strip_exif

#: Extension written for an original whose format we could decode but not name.
_DEFAULT_EXT = "bin"


@dataclass(frozen=True)
class NormalizeConfig:
    """Limits. Defaults track `Capabilities` (`min_image_px`, `max_payload_mb`) for
    MiniMax H3, but ingest must not import a model's caps — a photo is rejected for being
    unusable, not for being wrong for one vendor."""

    max_payload_bytes: int = 100 * 1024 * 1024
    min_side_px: int = 256
    #: Working-copy cap. Above the anchor's long edge, so no normalization ever forces an
    #: upscale that the anchor pass would then have to undo.
    max_side_px: int = 4096


@dataclass(frozen=True)
class Normalized:
    """The decoded image alongside its record. The image is not part of `NormalizedAsset`
    because that is a persisted row; this triple is in-process only.

    `raw_data` is the original upload, kept only until it has been written to the
    content-addressed `originals/` key — the pipeline drops it immediately afterwards rather
    than carry a second copy of a 148-photo drop in memory.
    """

    asset: NormalizedAsset
    image: Image.Image
    raw_data: bytes = b""


def asset_id_for(sha256: str) -> str:
    """Deterministic asset id.

    Derived from content, never from a clock or a counter: re-running ingest on the same
    drop must produce the same ids, or every downstream idempotency key moves.
    """
    return f"a_{sha256[:16]}"


def extension_for(image: Image.Image, filename: str = "") -> str:
    """Original file extension, preferring the decoder's own answer to the filename's."""
    if image.format:
        fmt = image.format.lower()
        return "jpg" if fmt == "jpeg" else fmt
    _, _, suffix = filename.rpartition(".")
    return suffix.lower() if suffix and suffix != filename else _DEFAULT_EXT


def decode(data: bytes, *, config: NormalizeConfig | None = None) -> Image.Image:
    """Decode bytes to an image, size-checked before the decoder is handed anything."""
    cfg = config or NormalizeConfig()
    if len(data) > cfg.max_payload_bytes:
        raise ImageTooLarge(f"{len(data)} bytes exceeds cap {cfg.max_payload_bytes}")
    try:
        image = Image.open(io.BytesIO(data))
        image.load()
    except Image.DecompressionBombError as exc:
        raise ImageTooLarge(f"decompression bomb: {exc}") from exc
    except (UnidentifiedImageError, OSError, ValueError) as exc:
        raise UnreadableImage(f"cannot decode image: {exc}") from exc
    return image


def to_rgb(image: Image.Image) -> Image.Image:
    """Flatten to RGB on white.

    Transparency has to resolve to something before a video model sees it, and white is
    what the reference end card was built on (`-background white -alpha remove`).
    """
    if image.mode == "RGB":
        return image
    if image.mode in {"RGBA", "LA", "P", "PA"}:
        rgba = image.convert("RGBA")
        flat = Image.new("RGB", rgba.size, (255, 255, 255))
        flat.paste(rgba, mask=rgba.split()[-1])
        return flat
    return image.convert("RGB")


def fit_within(image: Image.Image, max_side_px: int) -> Image.Image:
    """Downscale so the long edge is at most `max_side_px`. Never upscales."""
    long_edge = max(image.size)
    if long_edge <= max_side_px:
        return image
    scale = max_side_px / long_edge
    size = (max(1, round(image.width * scale)), max(1, round(image.height * scale)))
    return image.resize(size, Image.Resampling.LANCZOS)


def encode_png(image: Image.Image) -> bytes:
    """PNG bytes with **no EXIF**.

    Measured with Pillow 12.3: a PNG will happily carry `Orientation=6` in an eXIf chunk
    with un-rotated pixels. Writing through this function is what prevents it.
    """
    buffer = io.BytesIO()
    strip_exif(image).save(buffer, format="PNG", exif=None)
    return buffer.getvalue()


def normalize(raw: RawAsset, *, config: NormalizeConfig | None = None) -> Normalized:
    """Decode -> bake orientation -> RGB -> size-clamp -> fingerprint.

    The perceptual hash is taken *after* orientation correction, so a photo and its
    sideways twin dedupe against each other instead of reading as two different pictures.
    """
    cfg = config or NormalizeConfig()
    decoded = decode(raw.data, config=cfg)
    raw_size = decoded.size
    upright, orientation = apply_orientation(decoded)
    image = fit_within(to_rgb(upright), cfg.max_side_px)

    if min(image.size) < cfg.min_side_px:
        raise ImageTooSmall(f"{image.size} has a side below {cfg.min_side_px}px")

    asset = NormalizedAsset(
        asset_id=asset_id_for(raw.sha256),
        sha256=raw.sha256,
        phash=phash_hex(image),
        width=image.width,
        height=image.height,
        exif_orientation=orientation,
        raw_width=raw_size[0],
        raw_height=raw_size[1],
        filename=raw.filename,
        source=raw.source,
    )
    return Normalized(asset=asset, image=image, raw_data=raw.data)


def read_orientation_tag(data: bytes) -> int:
    """Orientation tag present in *these bytes*, or 1.

    Used by verification on the persisted artifact. A separate entry point from
    `orientation.read_orientation` on purpose: verification must re-read the file, not
    inspect the object it just wrote.
    """
    try:
        with Image.open(io.BytesIO(data)) as image:
            value = image.getexif().get(ORIENTATION_TAG)
    except (UnidentifiedImageError, OSError, ValueError) as exc:
        raise UnreadableImage(f"cannot read back artifact: {exc}") from exc
    return value if isinstance(value, int) and 1 <= value <= 8 else 1
