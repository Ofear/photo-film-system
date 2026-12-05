"""Asset, anchor and image-geometry vocabulary.

Promoted from `pfs_ingest.models` (S2's CCR `ingest-asset-and-anchor-types.md`), deferred until
S8 and S10 had stated their needs so the shape was not designed from one consumer's view. Four
sections read this: S3 produces face and text geometry, S2 verifies against it, S10 draws it on
the Gate A screen, S7 uses it on contact sheets. Four sections inventing four box conventions —
xywh vs corners, absolute vs fractional, stored vs displayed coordinates — is exactly the
divergence `docs/08 §1` exists to prevent.

**Two conventions are frozen here, because they are the parts that fail silently:**

1. **Boxes are always in DISPLAYED (post-orientation) coordinates.** Anything else is mapped at
   the boundary that produces it. A face box in stored-pixel coordinates on an `Orientation=6`
   photo is rotated 90 degrees from what a viewer sees, and using it unmapped puts the crop
   around empty sky. That is a correctness bug, not a style preference.
2. **A feature with no box is NOT "satisfied".** It is unverifiable, and it is reported as such.
   Silently passing an unverifiable text feature is how a clipped word ships.

Deliberately NOT promoted: `RawAsset` (holds bytes and belongs to the upload path),
`DuplicateGroup`, `DedupeReport`, `IngestReport`. Those describe one ingest *run* rather than
naming a thing other sections pass around, so they stay in `pfs_ingest`.
"""

from __future__ import annotations

from enum import StrEnum

from pydantic import model_validator

from .enums import Severity
from .values import Frozen


class Box(Frozen):
    """A pixel rectangle in the coordinate space of a named image.

    Always integer pixels, always in *displayed* space (convention 1 above). Every transform —
    orientation, crop, resize — has an explicit mapping function, because coordinates silently
    interpreted in the wrong space are the same class of bug as the orientation flag itself.
    """

    x: int
    y: int
    w: int
    h: int

    @model_validator(mode="after")
    def _positive(self) -> Box:
        if self.w <= 0 or self.h <= 0:
            raise ValueError(f"box must have positive extent, got {self.w}x{self.h}")
        return self

    @property
    def right(self) -> int:
        return self.x + self.w

    @property
    def bottom(self) -> int:
        return self.y + self.h

    @property
    def area(self) -> int:
        return self.w * self.h

    @property
    def center(self) -> tuple[float, float]:
        return (self.x + self.w / 2, self.y + self.h / 2)

    def contains(self, other: Box, *, pad: int = 0) -> bool:
        """True when `other`, grown by `pad` on every side, lies wholly inside self."""
        return (
            self.x <= other.x - pad
            and self.y <= other.y - pad
            and self.right >= other.right + pad
            and self.bottom >= other.bottom + pad
        )

    def intersection_area(self, other: Box) -> int:
        w = min(self.right, other.right) - max(self.x, other.x)
        h = min(self.bottom, other.bottom) - max(self.y, other.y)
        return w * h if w > 0 and h > 0 else 0

    def translated(self, dx: int, dy: int) -> Box:
        return Box(x=self.x + dx, y=self.y + dy, w=self.w, h=self.h)

    def scaled(self, sx: float, sy: float) -> Box:
        """Scale about the origin, keeping at least one pixel of extent."""
        x0 = round(self.x * sx)
        y0 = round(self.y * sy)
        x1 = round(self.right * sx)
        y1 = round(self.bottom * sy)
        return Box(x=x0, y=y0, w=max(1, x1 - x0), h=max(1, y1 - y0))


class FeatureKind(StrEnum):
    """What an anchor feature is, because the two are verified differently.

    A clipped FACE is a composition failure. Clipped TEXT is *corruption* — half a glyph reads
    as a rendering defect, and the QC severity table calls text corruption blocking.
    """

    FACE = "face"
    TEXT = "text"


class AnchorFeature(Frozen):
    """Something that must survive the crop.

    `box=None` means "the analyzer said this exists but gave no geometry". Per convention 2 that
    is NOT satisfied — it is reported as unverifiable.
    """

    kind: FeatureKind
    label: str = ""
    box: Box | None = None
    required: bool = True
    weight: float = 1.0
    #: Set when the crop excluded this feature entirely. Distinct from "no geometry": one is a
    #: trade-off we chose and can explain, the other is something nobody can verify. The
    #: reference project shipped `image47` having deliberately dropped a tray for a face.
    dropped_by_crop: bool = False

    @model_validator(mode="after")
    def _weight_positive(self) -> AnchorFeature:
        if self.weight <= 0:
            raise ValueError("weight must be > 0")
        return self

    @property
    def verifiable(self) -> bool:
        """Whether this feature can be checked at all. `False` is a finding, never a pass."""
        return self.box is not None


class AnchorFormat(Frozen):
    """The single output ratio every anchor is forced to.

    Keyframe mode inherits the anchors' ratio (`Capabilities.ratio_from_anchors`), so both
    anchors of a clip must be pixel-identical in shape or the model picks one arbitrarily.
    """

    width: int = 2560
    height: int = 1440
    name: str = "16x9"

    @model_validator(mode="after")
    def _sane(self) -> AnchorFormat:
        if self.width <= 0 or self.height <= 0:
            raise ValueError("anchor format must be positive")
        return self

    @property
    def ratio(self) -> float:
        return self.width / self.height

    @property
    def size(self) -> tuple[int, int]:
        return (self.width, self.height)


#: The reference project's one true anchor format: 16:9 at 2K, which is also what Hebrew
#: on-image text requires (`Capabilities.text_needs_max_res`).
ANCHOR_16X9 = AnchorFormat()


class NormalizedAsset(Frozen):
    """A decoded, orientation-corrected, EXIF-stripped RGB image plus its identity.

    `width`/`height` are the *displayed* dimensions — after the orientation flag has been baked
    into the pixels, which is what makes convention 1 checkable. `exif_orientation` is retained
    for the `asset` row and for mapping any pre-rotation geometry, **never to be re-applied.**
    """

    asset_id: str
    sha256: str
    phash: str
    width: int
    height: int
    exif_orientation: int = 1
    raw_width: int = 0
    raw_height: int = 0
    filename: str = ""
    source: str = "upload"
    original_key: str = ""
    normalized_key: str = ""

    @property
    def size(self) -> tuple[int, int]:
        return (self.width, self.height)


class CropPlan(Frozen):
    """Where the anchor comes from, and what the choice cost.

    A tall portrait at 16:9 forces a real trade-off — `image47` could keep the face *or* the
    tray, not both — so the losers are named rather than dropped silently.
    """

    box: Box
    free_axis: str  # "y" | "x" | "none"
    kept: tuple[str, ...] = ()
    lost: tuple[str, ...] = ()
    upscale_factor: float = 1.0


class Problem(Frozen):
    """A finding. `code` is stable and machine-readable; `message` is for humans.

    Generic on purpose — S2, S7 and S11 all needed something of this shape.
    """

    code: str
    severity: Severity
    message: str


class AnchorVerification(Frozen):
    """The result of checking the FINAL, persisted anchor.

    Everything here is measured on bytes read back out of storage. An intermediate image that
    looked right is exactly what hid the sideways clip in the reference project.
    """

    asset_id: str
    anchor_key: str
    size: tuple[int, int]
    orientation_tag: int
    phash_distance: int
    kept: tuple[str, ...] = ()
    lost: tuple[str, ...] = ()
    problems: tuple[Problem, ...] = ()

    @property
    def blocking(self) -> tuple[Problem, ...]:
        return tuple(p for p in self.problems if p.severity is Severity.BLOCKING)

    @property
    def ok(self) -> bool:
        return not self.blocking


class Anchor(Frozen):
    """A stored anchor plus everything needed to regenerate or audit it."""

    asset_id: str
    key: str
    format: AnchorFormat = ANCHOR_16X9
    plan: CropPlan
    phash: str
    #: In ANCHOR coordinates — displayed space, per convention 1.
    features: tuple[AnchorFeature, ...] = ()
    verification: AnchorVerification | None = None

    @property
    def ok(self) -> bool:
        return self.verification is not None and self.verification.ok

    @property
    def unverifiable_features(self) -> tuple[AnchorFeature, ...]:
        """Features the analyzer named but gave no geometry for. Convention 2: these are
        reported, never counted as satisfied."""
        return tuple(f for f in self.features if not f.verifiable)
