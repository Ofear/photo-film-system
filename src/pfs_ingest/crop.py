"""Face-aware crop to a single ratio.

Keyframe mode inherits the anchors' aspect ratio, so every photo in a film is forced to one
shape. On a tall portrait that is a genuine loss, not a formality: the reference `image47`
could keep the face **or** the tray at 16:9, and a human picked the one that also served the
transition. This planner makes that trade-off explicit and names what it dropped, so Gate A
reviews a decision instead of discovering a beheaded subject in a finished clip.

Method: take the largest box of the target ratio that fits (never letterbox — a bar would
become part of the generated frame), then slide it along its one free axis. Candidate
offsets come from the feature edges themselves rather than from a scan, so the planner is
exact and cheap; ties break towards the image centre, matching `-gravity center`.
"""

from __future__ import annotations

from collections.abc import Sequence

from .errors import CropImpossible
from .models import AnchorFeature, AnchorFormat, Box, CropPlan, FeatureKind

#: Padding demanded around TEXT, in *anchor* pixels. A glyph touching the frame edge reads
#: as corruption, which the severity table treats as blocking, so text gets a margin that
#: faces do not.
TEXT_PAD_ANCHOR_PX = 8


def label_features(features: Sequence[AnchorFeature]) -> tuple[tuple[str, AnchorFeature], ...]:
    """Attach a stable label to every feature, so kept/lost lists are readable and
    comparable across runs."""
    labelled: list[tuple[str, AnchorFeature]] = []
    counts: dict[str, int] = {}
    for feature in features:
        if feature.label:
            label = feature.label
        else:
            n = counts.get(feature.kind.value, 0)
            counts[feature.kind.value] = n + 1
            label = f"{feature.kind.value}#{n}"
        labelled.append((label, feature))
    return tuple(labelled)


def max_ratio_box(size: tuple[int, int], ratio: float) -> tuple[int, int, str]:
    """Largest (w, h) of `ratio` that fits in `size`, plus which axis is left free."""
    width, height = size
    if width <= 0 or height <= 0:
        raise CropImpossible(f"degenerate source size {size}")
    if abs(width / height - ratio) < 1e-9:
        return width, height, "none"
    if width / height > ratio:
        # Wider than target: full height, slide horizontally.
        crop_w = max(1, round(height * ratio))
        return min(width, crop_w), height, "x"
    crop_h = max(1, round(width / ratio))
    return width, min(height, crop_h), "y"


def _pad_for(feature: AnchorFeature, crop_len: int, anchor_len: int) -> int:
    """Text padding expressed in source pixels for this crop's scale."""
    if feature.kind is not FeatureKind.TEXT:
        return 0
    return max(1, round(TEXT_PAD_ANCHOR_PX * crop_len / anchor_len))


def _candidates(
    labelled: Sequence[tuple[str, AnchorFeature]],
    *,
    axis: str,
    crop_len: int,
    max_offset: int,
    pads: dict[str, int],
) -> list[int]:
    """Offsets worth evaluating: the extremes, the centre, and every alignment that puts a
    feature flush against either edge or centred in the crop."""
    values: set[int] = {0, max_offset, max_offset // 2}
    for label, feature in labelled:
        box = feature.box
        if box is None:
            continue
        pad = pads[label]
        low = (box.y if axis == "y" else box.x) - pad
        high = (box.bottom if axis == "y" else box.right) + pad
        centre = (low + high) / 2
        values.update({low, high - crop_len, round(centre - crop_len / 2)})
    return sorted({min(max(0, v), max_offset) for v in values})


def plan_crop(
    size: tuple[int, int],
    features: Sequence[AnchorFeature] = (),
    *,
    fmt: AnchorFormat,
) -> CropPlan:
    """Choose the crop for one photo.

    Preference order, applied as a lexicographic score:
      1. keep the most feature weight *wholly* inside (a partly-included face is a cut face)
      2. then maximise covered feature area, so a crop that cannot keep a face whole still
         keeps as much of it as possible
      3. then sit closest to the features' weighted centroid
      4. then closest to the image centre, then the smallest offset — pure tie-breaks, so
         the plan is reproducible
    """
    crop_w, crop_h, axis = max_ratio_box(size, fmt.ratio)
    labelled = label_features(features)
    anchor_len = fmt.height if axis == "y" else fmt.width
    crop_len = crop_h if axis == "y" else crop_w
    pads = {label: _pad_for(f, crop_len, anchor_len) for label, f in labelled}
    geometric = [(label, f) for label, f in labelled if f.box is not None]

    if axis == "none":
        offset = 0
    else:
        max_offset = (size[1] - crop_h) if axis == "y" else (size[0] - crop_w)
        offsets = _candidates(
            labelled, axis=axis, crop_len=crop_len, max_offset=max_offset, pads=pads
        )
        offset = max(
            offsets,
            key=lambda o: _score(
                _box_at(o, axis, crop_w, crop_h),
                geometric,
                pads=pads,
                size=size,
                offset=o,
            ),
        )

    box = _box_at(offset, axis, crop_w, crop_h)
    kept = tuple(
        label for label, f in geometric if box.contains(_require(f.box), pad=pads[label])
    )
    lost = tuple(label for label, _ in geometric if label not in kept)
    return CropPlan(
        box=box,
        free_axis=axis,
        kept=kept,
        lost=lost,
        upscale_factor=round(fmt.width / box.w, 4),
    )


def apply_plan_to_feature(
    feature: AnchorFeature, plan: CropPlan, fmt: AnchorFormat
) -> AnchorFeature:
    """Re-express a feature in ANCHOR coordinates: translate by the crop origin, then scale
    by the resize. Features that fall entirely outside the crop keep no box — there is no
    honest geometry for them in the anchor."""
    if feature.box is None:
        return feature
    if plan.box.intersection_area(feature.box) == 0:
        return feature.model_copy(update={"box": None, "dropped_by_crop": True})
    local = feature.box.translated(-plan.box.x, -plan.box.y)
    scaled = local.scaled(fmt.width / plan.box.w, fmt.height / plan.box.h)
    return feature.model_copy(update={"box": scaled})


def _box_at(offset: int, axis: str, crop_w: int, crop_h: int) -> Box:
    if axis == "y":
        return Box(x=0, y=offset, w=crop_w, h=crop_h)
    if axis == "x":
        return Box(x=offset, y=0, w=crop_w, h=crop_h)
    return Box(x=0, y=0, w=crop_w, h=crop_h)


def _require(box: Box | None) -> Box:
    if box is None:  # pragma: no cover - guarded by callers filtering on box is not None
        raise CropImpossible("feature without geometry cannot be measured")
    return box


def _score(
    box: Box,
    geometric: Sequence[tuple[str, AnchorFeature]],
    *,
    pads: dict[str, int],
    size: tuple[int, int],
    offset: int,
) -> tuple[float, float, float, float, int]:
    contained = 0.0
    coverage = 0.0
    weight_sum = 0.0
    cx = cy = 0.0
    for label, feature in geometric:
        fbox = _require(feature.box)
        weight = feature.weight * (2.0 if feature.required else 1.0)
        if box.contains(fbox, pad=pads[label]):
            contained += weight
        coverage += weight * box.intersection_area(fbox) / fbox.area
        fx, fy = fbox.center
        cx += weight * fx
        cy += weight * fy
        weight_sum += weight

    box_cx, box_cy = box.center
    if weight_sum:
        centroid_dist = abs(box_cx - cx / weight_sum) + abs(box_cy - cy / weight_sum)
    else:
        centroid_dist = 0.0
    centre_dist = abs(box_cx - size[0] / 2) + abs(box_cy - size[1] / 2)
    return (contained, coverage, -centroid_dist, -centre_dist, -offset)
