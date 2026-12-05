"""Where face and text geometry comes from.

Ingest does not detect faces — `VisionProvider` (S3's dependency) owns per-photo
understanding and the `asset_analysis` row already carries `face_boxes` and `on_image_text`
(`docs/03 §1`). Ingest only needs the geometry, so it consumes it through a narrow local
protocol and ships an adapter over the contract provider plus a static source for tests.

The one piece of real work here is the coordinate space. A detector handed the file as-is
reports boxes against the *stored* pixels, which for `Orientation=6` are rotated 90 degrees
from what anyone looking at the photo sees. Boxes are therefore declared as `stored` or
`displayed` and mapped explicitly — never assumed.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Protocol, runtime_checkable

from pfs_contracts.protocols import analyze_image

from .models import AnchorFeature, Box, FeatureKind
from .normalize import Normalized, encode_png
from .orientation import displayed_size, map_box

#: Minimal schema handed to a VisionProvider when the caller supplies none. Ingest asks only
#: for geometry; tone, activity and quality are S3's business.
ANCHOR_FEATURE_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "face_boxes": {"type": "array", "items": {"type": "array"}},
        "on_image_text": {"type": "array"},
    },
}


@runtime_checkable
class FeatureSource(Protocol):
    """Supplies the things that must survive the crop, in *displayed* coordinates."""

    def features(self, normalized: Normalized) -> tuple[AnchorFeature, ...]: ...


@dataclass
class StaticFeatureSource:
    """Canned geometry keyed by asset id or filename stem.

    Deterministic and offline, per the fakes rule: a section building against this cannot
    write code that depends on a vision model being reachable.
    """

    by_key: dict[str, tuple[AnchorFeature, ...]] = field(default_factory=dict)
    default: tuple[AnchorFeature, ...] = ()

    def features(self, normalized: Normalized) -> tuple[AnchorFeature, ...]:
        asset = normalized.asset
        stem = Path(asset.filename).stem
        for key in (asset.asset_id, asset.filename, stem):
            if key in self.by_key:
                return self.by_key[key]
        return self.default


@dataclass
class VisionFeatureSource:
    """Adapter over `pfs_contracts.protocols.VisionProvider` / `BytesVisionProvider`.

    Ingest holds bytes and a decoded image, never a path — originals live in object storage
    under a content-addressed key. It used to write a scratch PNG per photo purely to satisfy
    the Path-only signature, which is 148 pointless encodes on the reference corpus. The
    contract now supplies `analyze_image`, which hands bytes straight to a bytes-native provider
    and falls back to a temp file only for a Path-only one.

    `scratch_dir` is retained and still honoured when set: it is the only way to inspect what was
    actually sent to the provider, which is worth keeping for debugging a bad payload. When it is
    unset nothing touches the disk.
    """

    provider: Any  # VisionProvider — structural, so a fake needs no import here
    schema: dict[str, Any] = field(default_factory=lambda: dict(ANCHOR_FEATURE_SCHEMA))
    scratch_dir: Path | None = None
    #: "displayed" (boxes already match the upright image) or "stored" (pre-rotation).
    coordinate_space: str = "displayed"
    face_weight: float = 1.0
    text_weight: float = 2.0

    def features(self, normalized: Normalized) -> tuple[AnchorFeature, ...]:
        png = encode_png(normalized.image)
        if self.scratch_dir is not None:
            data = self.provider.analyze(self._write(normalized, png), self.schema)
        else:
            data = analyze_image(self.provider, png, self.schema)
        return self.parse(data, normalized)

    def parse(self, data: Mapping[str, Any], normalized: Normalized) -> tuple[AnchorFeature, ...]:
        """Turn a `VisionProvider` payload into features. Public because S3's real payload
        will need round-tripping in tests without a provider in the loop."""
        out: list[AnchorFeature] = []
        for i, raw in enumerate(data.get("face_boxes") or ()):
            box = parse_box(raw, normalized.asset.size)
            if box is None:
                continue
            out.append(
                AnchorFeature(
                    kind=FeatureKind.FACE,
                    label=f"face#{i}",
                    box=self._to_displayed(box, normalized),
                    weight=self.face_weight,
                )
            )
        for i, raw in enumerate(data.get("on_image_text") or ()):
            box = parse_box(raw, normalized.asset.size) if not isinstance(raw, str) else None
            label = raw if isinstance(raw, str) else str(_get(raw, "text", f"text#{i}"))
            out.append(
                AnchorFeature(
                    kind=FeatureKind.TEXT,
                    label=f"text#{i}:{label}"[:64],
                    box=None if box is None else self._to_displayed(box, normalized),
                    weight=self.text_weight,
                )
            )
        return tuple(out)

    def _to_displayed(self, box: Box, normalized: Normalized) -> Box:
        if self.coordinate_space == "displayed":
            return box
        asset = normalized.asset
        stored = (asset.raw_width, asset.raw_height)
        upright = map_box(box, stored, asset.exif_orientation)
        shown_w, _ = displayed_size(stored, asset.exif_orientation)
        # normalize() may have downscaled the working copy; carry that through.
        scale = asset.width / shown_w if shown_w else 1.0
        return upright.scaled(scale, scale)

    def _write(self, normalized: Normalized, png: bytes) -> Path:
        """Only reached when `scratch_dir` is set, i.e. someone asked to keep the payload.
        Written through `encode_png` like every other artifact, so it cannot reintroduce an
        orientation flag."""
        directory = self.scratch_dir
        assert directory is not None
        directory.mkdir(parents=True, exist_ok=True)
        path = directory / f"{normalized.asset.asset_id}.png"
        path.write_bytes(png)
        return path


def parse_box(raw: Any, size: tuple[int, int]) -> Box | None:
    """Accept the shapes a vision payload actually arrives in.

    `[x, y, w, h]` or `[x0, y0, x1, y1]` lists, `{x,y,w,h}` or `{x0,y0,x1,y1}` /
    `{left,top,right,bottom}` mappings, in absolute pixels or 0..1 fractions. Anything else
    returns None rather than raising: one unparseable box must not lose the whole photo, and
    a missing box is reported as unverifiable downstream.
    """
    values, style = _extract(raw)
    if values is None or style is None:
        return None
    a, b, c, d = values
    if all(0.0 <= v <= 1.0 for v in values) and max(values) <= 1.0:
        width, height = size
        a, b = a * width, b * height
        c, d = (c * width, d * height)
    x0, y0 = a, b
    x1, y1 = (a + c, b + d) if style == "wh" else (c, d)
    left, right = sorted((round(x0), round(x1)))
    top, bottom = sorted((round(y0), round(y1)))
    if right - left <= 0 or bottom - top <= 0:
        return None
    return Box(x=left, y=top, w=right - left, h=bottom - top)


def _extract(raw: Any) -> tuple[tuple[float, float, float, float] | None, str | None]:
    if isinstance(raw, Sequence) and not isinstance(raw, str | bytes) and len(raw) == 4:
        try:
            return (tuple(float(v) for v in raw), "wh")  # type: ignore[return-value]
        except (TypeError, ValueError):
            return (None, None)
    if isinstance(raw, Mapping):
        for keys, style in (
            (("x", "y", "w", "h"), "wh"),
            (("x", "y", "width", "height"), "wh"),
            (("x0", "y0", "x1", "y1"), "xy"),
            (("left", "top", "right", "bottom"), "xy"),
        ):
            if all(k in raw for k in keys):
                try:
                    return (tuple(float(raw[k]) for k in keys), style)  # type: ignore[return-value]
                except (TypeError, ValueError):
                    return (None, None)
        if "box" in raw:
            return _extract(raw["box"])
        if "bbox" in raw:
            return _extract(raw["bbox"])
    return (None, None)


def _get(raw: Any, key: str, fallback: str) -> Any:
    return raw.get(key, fallback) if isinstance(raw, Mapping) else fallback
