"""Fixed enumerations. Values are frozen by docs/02-INTERFACES.md §7.

Every name used in a contract signature is defined here or in values.py. An undefined
enum is how twelve teams end up with twelve incompatible definitions.
"""

from enum import StrEnum


class OccluderKind(StrEnum):
    """What physically covers the lens during a scene change.

    PARTICLE and LIGHT are retained deliberately so V1 can *reject them explicitly*
    rather than fail silently. Both caused rejected cross-dissolves in the reference
    project: confetti (clip 12) and a daylight bloom (clip 16).
    """

    CLOTH = "cloth"
    LIQUID = "liquid"
    SOLID_OBJECT = "solid_object"
    ARCHITECTURAL_EDGE = "architectural_edge"
    MOTION_BLUR = "motion_blur"
    VAPOUR = "vapour"
    PARTICLE = "particle"  # banned for scene changes — does not occlude
    LIGHT = "light"  # banned for scene changes — not matter


#: Occluders that cannot hide a scene change: gaps or transparency leave both scenes visible.
BANNED_OCCLUDERS: frozenset[OccluderKind] = frozenset({OccluderKind.PARTICLE, OccluderKind.LIGHT})


class DeviceFamily(StrEnum):
    """Transition device families. Variety is enforced on *family*, not device (V7).

    The reference user rejected four variations of "thing crosses the lens" offered as
    four distinct ideas, which is why the unit of variety is this coarse.
    """

    CAMERA_MOTION = "camera_motion"
    OBJECT_OCCLUSION = "object_occlusion"
    ARCHITECTURAL = "architectural"
    CONTINUOUS_TRAVEL = "continuous_travel"
    ENVIRONMENT = "environment"
    REALITY_WARP = "reality_warp"
    ACTION_DRIVEN = "action_driven"
    TEMPORAL = "temporal"

    #: Never selectable. Named for the same reason OccluderKind keeps PARTICLE and LIGHT:
    #: a device the library cannot spell is a device that gets rejected by a silent `None`
    #: instead of by name. Both produced the dissolve — confetti in clip 12, bloom in 16.
    PARTICLE = "particle"
    EFFECT = "effect"


class Tone(StrEnum):
    """How a photo reads emotionally. A first-class VLM output, never a derived score.

    This is the most decisive input to the highest-risk automated step in the system: the
    reference photo folder held Memorial Day photos, a memorial ceremony, an IDF unit visit
    and CPR drills alongside party shots, and a high-quality memorial photo must still be
    excluded from a celebration film. Values fixed by docs/03 §1.

    An unmappable or absent tone is `None`, not a guess — the conservative-bias rule in
    docs/05 §2.1 requires an unclassified photo to be EXCLUDED. Mapping raw vision output
    onto these values is the analysis section's job, so a surprising label degrades to
    None-and-excluded rather than raising mid-film.
    """

    CELEBRATORY = "celebratory"
    NEUTRAL = "neutral"
    SOMBER = "somber"
    CEREMONIAL = "ceremonial"
    CLINICAL = "clinical"


#: Tones a *celebration* film usually does not want. **A named set for presets to reference, not a
#: universal rule** — `CELEBRATION_FILM` opts into it; a documentary or a memorial film wants the
#: opposite. This previously read "may never appear without a human override", which made one
#: film's editorial judgement into a platform prohibition. Curation reports the tone; the active
#: `PolicyPack` decides whether it excludes.
EXCLUDING_TONES: frozenset[Tone] = frozenset({Tone.SOMBER, Tone.CEREMONIAL, Tone.CLINICAL})


#: Families that may never be selected for a transition. Mirrors BANNED_OCCLUDERS.
BANNED_DEVICE_FAMILIES: frozenset[DeviceFamily] = frozenset(
    {DeviceFamily.PARTICLE, DeviceFamily.EFFECT}
)

#: Families that can carry an identity change between two different groups of people (V8).
#: An in-view morph erased every head for 0.8s in clip 11.
IDENTITY_SAFE_FAMILIES: frozenset[DeviceFamily] = frozenset(
    {DeviceFamily.CONTINUOUS_TRAVEL, DeviceFamily.OBJECT_OCCLUSION}
)


class AmbienceKind(StrEnum):
    """The ambience a clip sits in. WHICH ambience is planning intent; HOW it is worded is the
    compiler's, exactly like the occluder.

    S4 argued this and was right: ambience follows from the two photos — a production hall does
    not sound like a restaurant — and it is a creative choice a human should be able to review at
    Gate B. Leaving the planner silent would put the choice inside the layer that is supposed to
    only render one, and make it invisible at the gate.

    Values are clustered from the 23 shipped prompts' `overall_soundscape:` lines rather than
    invented — the reference film really did use exactly these settings.
    """

    PARTY_INDOOR = "party_indoor"          # "indoor party ambience, cups being set down"
    DINING = "dining"                      # "busy restaurant interior, cutlery and glasses"
    KITCHEN_COUNTER = "kitchen_counter"     # "counter conversation and a hissing fryer"
    HALL_ROOM_TONE = "hall_room_tone"       # "echoing tiled acoustic of a crowded entrance hall"
    BREAK_ROOM = "break_room"               # "break-room conversation and cardboard rustle"
    INDUSTRIAL_YARD = "industrial_yard"     # "wind across concrete, a distant compressor hum"
    OUTDOOR_NATURE = "outdoor_nature"       # "wind through long grass, leaves stirring, birds"
    OPEN_ROAD = "open_road"                 # "running-shoe footfalls strike the asphalt"
    SKY_AIR = "sky_air"                     # "high clean airy wind with a soft warm shimmer"


class EntryMode(StrEnum):
    """How an object arrives in frame.

    FROM_FRAME_EDGE is the fix for the immutable-first-frame problem: a prop described as
    already present that is not visibly there contradicts the anchor, and the model
    substitutes whatever really is there (clip 19 lost its milk pour twice this way).
    """

    FROM_FRAME_EDGE = "from_frame_edge"
    CAMERA_TRAVELS_INTO = "camera_travels_into"
    NATIVE_TO_SCENE = "native_to_scene"


class CoverageMode(StrEnum):
    FULL_FRAME = "full_frame"
    PARTIAL = "partial"  # permitted only when role == HARD_CUT


class BrightnessClass(StrEnum):
    """DARK occluders trade dissolve risk for dead-hold risk (16b: 0.67s of full black)."""

    BRIGHT = "bright"
    NEUTRAL = "neutral"
    DARK = "dark"


class ClipRole(StrEnum):
    BODY = "body"
    OPENER = "opener"
    END_CARD = "end_card"  # a frozen tail is CORRECT here — QC suppresses freeze metrics
    HARD_CUT = "hard_cut"  # deliberate discontinuity: no occluder, no join measurement


class GenMode(StrEnum):
    """Mutually exclusive on MiniMax H3: reference_image cannot mix with first/last_frame."""

    KEYFRAME = "keyframe"
    REFERENCE = "reference"


class CameraVerb(StrEnum):
    """Documented camera vocabulary. Written as natural English in prose by the compiler,
    never emitted as stacked labels."""

    PUSH_IN = "push_in"
    PULL_OUT = "pull_out"
    TRUCK_LEFT = "truck_left"
    TRUCK_RIGHT = "truck_right"
    TILT_UP = "tilt_up"
    TILT_DOWN = "tilt_down"
    PEDESTAL_UP = "pedestal_up"
    PEDESTAL_DOWN = "pedestal_down"
    ARC = "arc"
    TRACKING = "tracking"
    WHIP_PAN = "whip_pan"
    STATIC = "static"


class Amplitude(StrEnum):
    SMALL = "small"
    MEDIUM = "medium"
    LARGE = "large"


class Speed(StrEnum):
    SLOW = "slow"
    MODERATE = "moderate"
    FAST = "fast"
    VERY_FAST = "very_fast"


class QCVerdict(StrEnum):
    PASS = "pass"
    REPAIR = "repair"
    ESCALATE = "escalate"


class Severity(StrEnum):
    """Severity ranking, not violation counting.

    Two flawed clips were deliberately kept in the reference film because every
    alternative broke a *harder* rule. An engine that counts violations rejects both.
    """

    BLOCKING = "blocking"  # unshippable: policy, fabricated speech/face, text corruption
    DEGRADING = "degrading"  # visibly worse but shippable
    COSMETIC = "cosmetic"  # record, never block


class FailureKind(StrEnum):
    API_ERROR = "api_error"
    BALANCE = "balance"
    STALLED = "stalled"
    DOWNLOAD = "download"
    POLICY = "policy"
    QC = "qc"
    INVALID_PAYLOAD = "invalid_payload"


class TaskStatus(StrEnum):
    """MiniMax H3 task statuses, verified against the live API."""

    QUEUED = "queued"
    RUNNING = "running"
    SUCCEEDED = "succeeded"
    FAILED = "failed"
    CANCELLED = "cancelled"


class CancelOutcome(StrEnum):
    CANCELLED = "cancelled"
    NOT_CANCELLABLE = "not_cancellable"  # e.g. MiniMax: a RUNNING task cannot be cancelled
    ALREADY_TERMINAL = "already_terminal"


class ValidationPhase(StrEnum):
    """Which side of the chaining boundary a rule can run on.

    STATIC rules run at Gate B, before any spend, from the plan alone.
    DEFERRED rules need the *resolved* first frame, which for every clip after the first
    does not exist until the previous clip has been generated.
    """

    STATIC = "static"
    DEFERRED = "deferred"
