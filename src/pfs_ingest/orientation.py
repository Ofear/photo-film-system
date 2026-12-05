"""EXIF orientation, handled once and then made impossible to re-apply.

The reference bug, verbatim: `image48.jpeg` is stored 2000x1500 with `Orientation=6` and is
*displayed* 1500x2000. Without correction the clip came out sideways. The subtler half is
that writing an intermediate PNG mid-pipeline carries the flag along — measured with
Pillow 12.3: `im.save(buf, "PNG", exif=im.info["exif"])` round-trips `Orientation=6` with
un-rotated pixels, so the next reader may or may not rotate again. Two rules follow:

1. Bake the flag into the pixels exactly once, at normalization.
2. Write every artifact with **no EXIF at all** (`strip_exif`), so nothing downstream can
   rotate a second time.

Coordinate mappings are here too. Face boxes reported against the *stored* pixels (which is
what a detector reading the file naively produces) must be mapped into displayed space
before they can be compared to a crop, and a mapping done by eye is the same bug again.
"""

from __future__ import annotations

from PIL import Image

from .models import Box

#: EXIF tag 274.
ORIENTATION_TAG = 274

#: Orientation -> the Pillow transpose that bakes it in. Matches `ImageOps.exif_transpose`.
TRANSPOSE_FOR_ORIENTATION: dict[int, int] = {
    2: Image.Transpose.FLIP_LEFT_RIGHT,
    3: Image.Transpose.ROTATE_180,
    4: Image.Transpose.FLIP_TOP_BOTTOM,
    5: Image.Transpose.TRANSPOSE,
    6: Image.Transpose.ROTATE_270,  # = 90 degrees clockwise
    7: Image.Transpose.TRANSVERSE,
    8: Image.Transpose.ROTATE_90,  # = 90 degrees counter-clockwise
}

#: Orientations that exchange width and height.
SWAPS_AXES: frozenset[int] = frozenset({5, 6, 7, 8})


def read_orientation(image: Image.Image) -> int:
    """The declared orientation, or 1 when absent/invalid.

    An unknown value is treated as 1 rather than raising: a corrupt flag must not cost a
    photo, it just means we cannot correct it.
    """
    try:
        value = image.getexif().get(ORIENTATION_TAG)
    except Exception:  # pragma: no cover - Pillow raises only on malformed EXIF blobs
        return 1
    if isinstance(value, int) and 1 <= value <= 8:
        return value
    return 1


def apply_orientation(image: Image.Image) -> tuple[Image.Image, int]:
    """Bake the orientation flag into the pixels. Returns the image and the flag applied.

    The returned image carries no orientation tag, so calling this twice is a no-op the
    second time — which is the property that keeps a mid-pipeline re-read safe.
    """
    orientation = read_orientation(image)
    method = TRANSPOSE_FOR_ORIENTATION.get(orientation)
    out = image if method is None else image.transpose(method)
    return strip_exif(out), orientation


def strip_exif(image: Image.Image) -> Image.Image:
    """Drop every EXIF block, in-place on the object's metadata dicts.

    `Image.save()` only writes EXIF it is handed (via `exif=` or `info["exif"]`), so
    clearing both is what guarantees no orientation tag reaches the file.
    """
    image.info.pop("exif", None)
    image.info.pop("Raw profile type exif", None)
    if "exif" in getattr(image, "encoderinfo", {}):  # pragma: no cover - defensive
        image.encoderinfo.pop("exif")
    return image


def displayed_size(stored: tuple[int, int], orientation: int) -> tuple[int, int]:
    """Size after the flag is applied."""
    w, h = stored
    return (h, w) if orientation in SWAPS_AXES else (w, h)


def map_point(
    point: tuple[float, float], stored: tuple[int, int], orientation: int
) -> tuple[float, float]:
    """Map a point from stored-pixel space into displayed space."""
    x, y = point
    w, h = stored
    match orientation:
        case 2:
            return (w - x, y)
        case 3:
            return (w - x, h - y)
        case 4:
            return (x, h - y)
        case 5:
            return (y, x)
        case 6:
            return (h - y, x)
        case 7:
            return (h - y, w - x)
        case 8:
            return (y, w - x)
        case _:
            return (x, y)


def map_box(box: Box, stored: tuple[int, int], orientation: int) -> Box:
    """Map a box from stored-pixel space into displayed space.

    Both corners are mapped and re-normalized, because half the orientations reflect and a
    naive corner-for-corner copy produces a negative extent.
    """
    x0, y0 = map_point((box.x, box.y), stored, orientation)
    x1, y1 = map_point((box.right, box.bottom), stored, orientation)
    left, right = sorted((x0, x1))
    top, bottom = sorted((y0, y1))
    return Box(
        x=round(left),
        y=round(top),
        w=max(1, round(right) - round(left)),
        h=max(1, round(bottom) - round(top)),
    )
