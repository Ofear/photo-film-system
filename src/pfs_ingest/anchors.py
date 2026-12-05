"""Anchor rendering and verification.

Verification reads the bytes **back out of storage**. That is the whole point: the reference
sideways clip was produced by a pipeline whose intermediate images all looked correct, and
the only artifact that matters is the one the model is actually handed. So the checks here
are deliberately paranoid about the final file:

* exact 2560x1440, with the transposed size reported as its own failure ("sideways")
* no EXIF orientation tag — a PNG *can* carry `Orientation=6` with un-rotated pixels
* the persisted picture is perceptually the crop we intended, which catches a rotate-or-
  re-render on write that happens to land on the right dimensions
* every required face whole, every text box whole plus a margin
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass, field

from PIL import Image

from pfs_contracts.domain.enums import Severity

from .crop import TEXT_PAD_ANCHOR_PX, apply_plan_to_feature, label_features, plan_crop
from .errors import AnchorVerificationFailed
from .fingerprint import hamming, phash_hex
from .keys import KeySpace
from .models import (
    ANCHOR_16X9,
    Anchor,
    AnchorFeature,
    AnchorFormat,
    AnchorVerification,
    Box,
    CropPlan,
    FeatureKind,
    Problem,
)
from .normalize import Normalized, decode, encode_png, read_orientation_tag

#: Bit distance above which the persisted anchor is not the picture we rendered.
#: PNG is lossless, so a correct write measures 0; the tolerance exists only so a future
#: lossy artifact format does not turn this into a false alarm.
MAX_PHASH_DRIFT = 6

#: Upscale beyond this is recorded, never blocked. Measured: image83 went 500px -> 2K (5.1x)
#: and was fine *because the arrival was still moving*. Sharp settles expose it; QC judges
#: that on the clip, not here.
UPSCALE_WARN_ABOVE = 4.0


def render_anchor(image: Image.Image, plan: CropPlan, fmt: AnchorFormat) -> Image.Image:
    """Crop then resize to the exact anchor size, in one pass, from the upright image.

    No intermediate file. Every extra write is another chance for an orientation flag to be
    re-applied, and this pipeline had that bug for real.
    """
    box = plan.box
    cropped = image.crop((box.x, box.y, box.right, box.bottom))
    return cropped.resize(fmt.size, Image.Resampling.LANCZOS)


def verify_anchor(
    data: bytes,
    *,
    asset_id: str,
    anchor_key: str,
    expected_phash: str,
    features: Sequence[AnchorFeature] = (),
    plan: CropPlan | None = None,
    fmt: AnchorFormat = ANCHOR_16X9,
    max_phash_drift: int = MAX_PHASH_DRIFT,
    upscale_warn_above: float = UPSCALE_WARN_ABOVE,
) -> AnchorVerification:
    """Check a persisted anchor. `features` must already be in anchor coordinates."""
    problems: list[Problem] = []
    with decode(data) as reread:
        size = reread.size
        actual_phash = phash_hex(reread)
    orientation_tag = read_orientation_tag(data)

    if size == (fmt.height, fmt.width) and size != fmt.size:
        problems.append(
            Problem(
                code="ANCHOR_SIDEWAYS",
                severity=Severity.BLOCKING,
                message=f"anchor is {size[0]}x{size[1]}, transposed from {fmt.width}x{fmt.height}",
            )
        )
    elif size != fmt.size:
        problems.append(
            Problem(
                code="ANCHOR_SIZE_MISMATCH",
                severity=Severity.BLOCKING,
                message=f"anchor is {size[0]}x{size[1]}, expected {fmt.width}x{fmt.height}",
            )
        )

    if orientation_tag != 1:
        problems.append(
            Problem(
                code="ANCHOR_ORIENTATION_FLAG",
                severity=Severity.BLOCKING,
                message=(
                    f"persisted anchor carries EXIF Orientation={orientation_tag}; a reader "
                    "that honours it will rotate the clip sideways"
                ),
            )
        )

    drift = hamming(expected_phash, actual_phash)
    if drift > max_phash_drift:
        problems.append(
            Problem(
                code="ANCHOR_CONTENT_DRIFT",
                severity=Severity.BLOCKING,
                message=f"persisted anchor differs from the rendered crop ({drift} bits)",
            )
        )

    frame = Box(x=0, y=0, w=size[0], h=size[1])
    kept: list[str] = []
    lost: list[str] = []
    for feature in features:
        label = feature.label or feature.kind.value
        if feature.box is None:
            lost.append(label)
            problems.append(_missing_geometry_problem(feature, label))
            continue
        pad = TEXT_PAD_ANCHOR_PX if feature.kind is FeatureKind.TEXT else 0
        if frame.contains(feature.box, pad=pad):
            kept.append(label)
            continue
        lost.append(label)
        problems.append(_clipped_problem(feature, label, pad))

    if plan is not None and plan.upscale_factor > upscale_warn_above:
        problems.append(
            Problem(
                code="ANCHOR_UPSCALED",
                severity=Severity.COSMETIC,
                message=(
                    f"{plan.upscale_factor:.1f}x upscale from a {plan.box.w}px crop; safe only "
                    "if the arrival is still moving"
                ),
            )
        )

    return AnchorVerification(
        asset_id=asset_id,
        anchor_key=anchor_key,
        size=size,
        orientation_tag=orientation_tag,
        phash_distance=drift,
        kept=tuple(kept),
        lost=tuple(lost),
        problems=tuple(problems),
    )


def _missing_geometry_problem(feature: AnchorFeature, label: str) -> Problem:
    """A feature with no box in the anchor. Two different things, reported differently.

    *Dropped by the crop* is a trade-off we made knowingly — a tall portrait at 16:9 keeps the
    face or the tray, and the reference project shipped exactly that. Degrading, and named, so
    Gate A reviews the decision. Except for required text: an end card that lost its wordmark
    is not a trade-off, it is a broken card.

    *No geometry at all* means the analyzer asserted the feature without locating it. Nobody
    can say whether the crop cut it, and an unverifiable claim about text is precisely what
    lets a clipped word ship.
    """
    is_text = feature.kind is FeatureKind.TEXT
    if feature.dropped_by_crop:
        if is_text and feature.required:
            severity = Severity.BLOCKING
        elif feature.required:
            severity = Severity.DEGRADING
        else:
            severity = Severity.COSMETIC
        return Problem(
            code="FEATURE_DROPPED",
            severity=severity,
            message=f"{label} lies outside the crop entirely and is not in the anchor",
        )
    severity = Severity.DEGRADING if is_text and feature.required else Severity.COSMETIC
    return Problem(
        code="FEATURE_UNVERIFIABLE",
        severity=severity,
        message=f"{label} has no geometry in the anchor: cannot verify it survived the crop",
    )


def _clipped_problem(feature: AnchorFeature, label: str, pad: int) -> Problem:
    if feature.kind is FeatureKind.TEXT:
        code, detail = "TEXT_CLIPPED", f"text box leaves less than {pad}px of margin"
    else:
        code, detail = "FACE_CUT", "face box is not wholly inside the anchor"
    severity = Severity.BLOCKING if feature.required else Severity.DEGRADING
    return Problem(code=code, severity=severity, message=f"{label}: {detail}")


@dataclass
class AnchorBuilder:
    """Renders, stores and verifies anchors for one project."""

    storage: object  # pfs_contracts.protocols.Storage — structural, no import needed
    keys: KeySpace
    fmt: AnchorFormat = field(default=ANCHOR_16X9)
    max_phash_drift: int = MAX_PHASH_DRIFT
    upscale_warn_above: float = UPSCALE_WARN_ABOVE

    def build(
        self, normalized: Normalized, features: Sequence[AnchorFeature] = ()
    ) -> Anchor:
        """Plan, render, store, then verify the stored bytes. Never raises on a bad anchor —
        it returns one carrying its verification, so a whole drop can be surveyed at Gate A
        before anything is rejected."""
        asset = normalized.asset
        plan = plan_crop(asset.size, features, fmt=self.fmt)
        rendered = render_anchor(normalized.image, plan, self.fmt)
        anchor_features = tuple(
            apply_plan_to_feature(f, plan, self.fmt) for f in _labelled(features)
        )
        expected_phash = phash_hex(rendered)
        key = self.keys.anchor(asset.asset_id, self.fmt.name)
        self.storage.put(key, encode_png(rendered))  # type: ignore[attr-defined]

        verification = verify_anchor(
            self.storage.get(key),  # type: ignore[attr-defined]
            asset_id=asset.asset_id,
            anchor_key=key,
            expected_phash=expected_phash,
            features=anchor_features,
            plan=plan,
            fmt=self.fmt,
            max_phash_drift=self.max_phash_drift,
            upscale_warn_above=self.upscale_warn_above,
        )
        return Anchor(
            asset_id=asset.asset_id,
            key=key,
            format=self.fmt,
            plan=plan,
            phash=expected_phash,
            features=anchor_features,
            verification=verification,
        )

    def build_or_raise(
        self, normalized: Normalized, features: Sequence[AnchorFeature] = ()
    ) -> Anchor:
        """Strict variant for callers that cannot proceed without a good anchor — the
        generation worker resolving a chain frame, for instance."""
        anchor = self.build(normalized, features)
        if not anchor.ok:
            codes = ", ".join(p.code for p in anchor.verification.blocking)  # type: ignore[union-attr]
            raise AnchorVerificationFailed(f"{anchor.key}: {codes}")
        return anchor


def _labelled(features: Sequence[AnchorFeature]) -> tuple[AnchorFeature, ...]:
    """Give every feature the same label the crop planner used, so kept/lost lists from the
    plan and from verification refer to the same things."""
    return tuple(f.model_copy(update={"label": label}) for label, f in label_features(features))
