"""PFS section: ingest & anchors. See `docs/08 §3`.

Intake is dirtier than anyone expects: the reference drop arrived unzipped out of a `.pptx`
with mixed orientations, duplicates at three sizes, a video and an mp3 among the photos, and
one JPEG carrying `Orientation=6` that produced a sideways clip.

The pipeline is: accept -> normalize (bake orientation, strip EXIF, RGB) -> fingerprint ->
dedupe -> face-aware crop to one 16:9 2560x1440 ratio -> verify the **persisted** anchor.

Two invariants hold the section together:

1. **Orientation is baked exactly once and never re-appliable.** Every artifact is written
   with no EXIF, because a PNG will otherwise carry the flag with un-rotated pixels.
2. **Verification measures the final file, read back out of storage.** Every intermediate in
   the reference pipeline looked correct; the anchor did not.
"""

from .anchors import (
    MAX_PHASH_DRIFT,
    UPSCALE_WARN_ABOVE,
    AnchorBuilder,
    render_anchor,
    verify_anchor,
)
from .crop import TEXT_PAD_ANCHOR_PX, apply_plan_to_feature, max_ratio_box, plan_crop
from .dedupe import DEFAULT_THRESHOLD, Deduper, dedupe
from .errors import (
    AnchorVerificationFailed,
    CropImpossible,
    DriveAuthError,
    DriveTransportError,
    ImageTooLarge,
    ImageTooSmall,
    IngestError,
    UnreadableImage,
)
from .features import (
    ANCHOR_FEATURE_SCHEMA,
    FeatureSource,
    StaticFeatureSource,
    VisionFeatureSource,
    parse_box,
)
from .fingerprint import hamming, phash, phash_hex, sha256_hex
from .keys import KeySpace
from .models import (
    ANCHOR_16X9,
    Anchor,
    AnchorFeature,
    AnchorFormat,
    AnchorVerification,
    Box,
    CropPlan,
    DedupeReport,
    DuplicateGroup,
    FeatureKind,
    IngestReport,
    NormalizedAsset,
    Problem,
    RawAsset,
)
from .normalize import (
    NormalizeConfig,
    Normalized,
    asset_id_for,
    decode,
    encode_png,
    normalize,
    read_orientation_tag,
)
from .orientation import (
    ORIENTATION_TAG,
    apply_orientation,
    displayed_size,
    map_box,
    map_point,
    read_orientation,
    strip_exif,
)
from .pipeline import IngestPipeline
from .sources import (
    DriveAsset,
    DriveListing,
    DriveTransport,
    GoogleDriveSource,
    OAuthToken,
    StaticTokenProvider,
    TokenProvider,
    UploadSource,
)

__all__ = [
    "ANCHOR_16X9",
    "ANCHOR_FEATURE_SCHEMA",
    "DEFAULT_THRESHOLD",
    "MAX_PHASH_DRIFT",
    "ORIENTATION_TAG",
    "TEXT_PAD_ANCHOR_PX",
    "UPSCALE_WARN_ABOVE",
    "Anchor",
    "AnchorBuilder",
    "AnchorFeature",
    "AnchorFormat",
    "AnchorVerification",
    "AnchorVerificationFailed",
    "Box",
    "CropImpossible",
    "CropPlan",
    "DedupeReport",
    "Deduper",
    "DriveAsset",
    "DriveAuthError",
    "DriveListing",
    "DriveTransport",
    "DriveTransportError",
    "DuplicateGroup",
    "FeatureKind",
    "FeatureSource",
    "GoogleDriveSource",
    "ImageTooLarge",
    "ImageTooSmall",
    "IngestError",
    "IngestPipeline",
    "IngestReport",
    "KeySpace",
    "NormalizeConfig",
    "Normalized",
    "NormalizedAsset",
    "OAuthToken",
    "Problem",
    "RawAsset",
    "StaticFeatureSource",
    "StaticTokenProvider",
    "TokenProvider",
    "UnreadableImage",
    "UploadSource",
    "VisionFeatureSource",
    "apply_orientation",
    "apply_plan_to_feature",
    "asset_id_for",
    "decode",
    "dedupe",
    "displayed_size",
    "encode_png",
    "hamming",
    "map_box",
    "map_point",
    "max_ratio_box",
    "normalize",
    "parse_box",
    "phash",
    "phash_hex",
    "plan_crop",
    "read_orientation",
    "read_orientation_tag",
    "render_anchor",
    "sha256_hex",
    "strip_exif",
    "verify_anchor",
]
