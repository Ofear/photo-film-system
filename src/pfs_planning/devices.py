"""The device library — data, not code (docs/02 §5).

The playbook's scorecard becomes a queryable table. The planner selects by *fit to the two
photos*, then filters on variety (V7) and risk. Nothing in here is a sentence a video model
will ever see: a device carries an `OccluderKind`, an `EntryMode`, a set of structured
source requirements and three risk levels. S5 turns that into prose.

`source_object` is the one string a device contributes, and it is never authored here — it
is copied verbatim from `PhotoFacts.objects` (or `PhotoFacts.setting`), i.e. from analysis
output. "MUST be plausible in the source photos" is only checkable if it comes *from* them.
Copied is not the same as safe, though: V6 now scans `occluder.source_object` because the
vision model volunteers verbs of its own, so `source_object_for` screens what it copies.

Two families in `DeviceFamily` — `ACTION_DRIVEN` and `TEMPORAL` — have no row in the §5
scorecard. `TEMPORAL` is used by the planner for a deliberate hard cut (a time jump needs no
device); `ACTION_DRIVEN` has no measured device yet and is deliberately left empty rather
than invented, since the risk columns below are measurements.
"""

from __future__ import annotations

from enum import StrEnum

from pfs_contracts.domain import (
    BANNED_DEVICE_FAMILIES,
    IDENTITY_SAFE_FAMILIES,
    BrightnessClass,
    CameraVerb,
    CoverageMode,
    DeviceFamily,
    EntryMode,
    Occluder,
    OccluderKind,
    PhotoFacts,
)
from pfs_contracts.validation import find_banned_verb
from pfs_contracts.validation.rules import MAX_DESCRIPTOR_WORDS

from ._base import Frozen


class RiskLevel(StrEnum):
    """Measured risk, not taste. Ordering matters — see `Device.risk_score`."""

    NONE = "none"
    LOW = "low"
    MEDIUM = "medium"
    HIGH = "high"


_RISK_WEIGHT: dict[RiskLevel, int] = {
    RiskLevel.NONE: 0,
    RiskLevel.LOW: 1,
    RiskLevel.MEDIUM: 2,
    RiskLevel.HIGH: 3,
}


class SourceRequirement(StrEnum):
    """What the two photos must actually contain for a device to be honest.

    The §5 table states these as English ("plausible fabric", "a held object"). They are
    enums here because the planner has to *check* them against analysis output, and a
    free-text requirement cannot be checked.
    """

    MOTIVATING_GESTURE = "motivating_gesture"
    FABRIC = "fabric"
    LIQUID_SOURCE = "liquid_source"
    VAPOUR_SOURCE = "vapour_source"
    HELD_OBJECT = "held_object"
    ARCHITECTURAL_EDGE = "architectural_edge"
    TWO_INTERIOR_LOCATIONS = "two_interior_locations"
    DENSE_COLOURFUL_OBJECT = "dense_colourful_object"
    CIRCULAR_ELEMENT = "circular_element"
    LOCKABLE_EMBLEM = "lockable_emblem"


class Device(Frozen):
    """One row of the §5 scorecard."""

    device_id: str
    family: DeviceFamily
    occluder_kind: OccluderKind | None
    entry: EntryMode = EntryMode.FROM_FRAME_EDGE
    brightness: BrightnessClass = BrightnessClass.NEUTRAL
    requires: tuple[SourceRequirement, ...] = ()
    camera: tuple[CameraVerb, ...] = ()

    dissolve_risk: RiskLevel = RiskLevel.NONE
    dead_hold_risk: RiskLevel = RiskLevel.NONE
    freeze_risk: RiskLevel = RiskLevel.NONE

    #: QC must judge this device on progressive build-up, not peak brightness. A cloud
    #: interior peaks ~201 against cloth's 213 and that is correct — a naive threshold
    #: rejects the clip the reference user called "perfect".
    judge_on_progressive_buildup: bool = False
    #: A dark architectural edge trades dissolve risk for dead-hold risk: 0.67s of full black.
    dead_hold_if_dark: bool = False

    @property
    def banned(self) -> bool:
        """Derived from the family rather than asserted per row.

        `BANNED_DEVICE_FAMILIES` is the contract's statement of what is never selectable, so a
        row cannot disagree with it. It replaces a local `banned: bool` flag that meant the
        same thing but could drift.
        """
        return self.family in BANNED_DEVICE_FAMILIES

    @property
    def risk_score(self) -> int:
        """Dissolve is weighted hardest: it is the one failure the user rejected four times."""
        return (
            3 * _RISK_WEIGHT[self.dissolve_risk]
            + 2 * _RISK_WEIGHT[self.freeze_risk]
            + _RISK_WEIGHT[self.dead_hold_risk]
        )

    @property
    def identity_safe(self) -> bool:
        """Can this device carry a change between two different groups of people (V8)?"""
        return self.family in IDENTITY_SAFE_FAMILIES

    def build_occluder(self, source_object: str) -> Occluder | None:
        """Coverage is always FULL_FRAME: V3 permits PARTIAL only for a HARD_CUT, which by
        definition has no occluder at all."""
        if self.occluder_kind is None:
            return None
        return Occluder(
            kind=self.occluder_kind,
            source_object=source_object,
            entry=self.entry,
            brightness_class=self.brightness,
            coverage=CoverageMode.FULL_FRAME,
        )


DEVICE_LIBRARY: tuple[Device, ...] = (
    Device(
        device_id="whip_pan",
        family=DeviceFamily.CAMERA_MOTION,
        occluder_kind=OccluderKind.MOTION_BLUR,
        entry=EntryMode.NATIVE_TO_SCENE,
        brightness=BrightnessClass.NEUTRAL,
        requires=(SourceRequirement.MOTIVATING_GESTURE,),
        camera=(CameraVerb.WHIP_PAN,),
        dissolve_risk=RiskLevel.NONE,
        dead_hold_risk=RiskLevel.NONE,
        freeze_risk=RiskLevel.NONE,
    ),
    Device(
        device_id="cloth_billow",
        family=DeviceFamily.OBJECT_OCCLUSION,
        occluder_kind=OccluderKind.CLOTH,
        entry=EntryMode.FROM_FRAME_EDGE,
        brightness=BrightnessClass.BRIGHT,
        requires=(SourceRequirement.FABRIC,),
        camera=(CameraVerb.TRUCK_LEFT,),
        freeze_risk=RiskLevel.LOW,
    ),
    Device(
        device_id="liquid_flood_drain",
        family=DeviceFamily.OBJECT_OCCLUSION,
        occluder_kind=OccluderKind.LIQUID,
        entry=EntryMode.FROM_FRAME_EDGE,
        brightness=BrightnessClass.BRIGHT,
        requires=(SourceRequirement.LIQUID_SOURCE,),
        camera=(CameraVerb.PUSH_IN,),
        freeze_risk=RiskLevel.LOW,
    ),
    Device(
        device_id="vapour_pass",
        family=DeviceFamily.ENVIRONMENT,
        occluder_kind=OccluderKind.VAPOUR,
        entry=EntryMode.CAMERA_TRAVELS_INTO,
        brightness=BrightnessClass.BRIGHT,
        requires=(SourceRequirement.VAPOUR_SOURCE,),
        camera=(CameraVerb.PEDESTAL_UP, CameraVerb.PUSH_IN),
        freeze_risk=RiskLevel.MEDIUM,
        judge_on_progressive_buildup=True,
    ),
    Device(
        device_id="solid_object_past_lens",
        family=DeviceFamily.OBJECT_OCCLUSION,
        occluder_kind=OccluderKind.SOLID_OBJECT,
        entry=EntryMode.FROM_FRAME_EDGE,
        requires=(SourceRequirement.HELD_OBJECT,),
        camera=(CameraVerb.TRUCK_RIGHT,),
        freeze_risk=RiskLevel.HIGH,
    ),
    Device(
        device_id="architectural_edge",
        family=DeviceFamily.ARCHITECTURAL,
        occluder_kind=OccluderKind.ARCHITECTURAL_EDGE,
        entry=EntryMode.CAMERA_TRAVELS_INTO,
        brightness=BrightnessClass.BRIGHT,  # bright or blurred wherever the composition allows
        requires=(SourceRequirement.ARCHITECTURAL_EDGE,),
        camera=(CameraVerb.TRACKING,),
        dead_hold_risk=RiskLevel.HIGH,
        freeze_risk=RiskLevel.LOW,
        dead_hold_if_dark=True,
    ),
    Device(
        device_id="walk_through",
        family=DeviceFamily.CONTINUOUS_TRAVEL,
        occluder_kind=OccluderKind.ARCHITECTURAL_EDGE,
        entry=EntryMode.CAMERA_TRAVELS_INTO,
        requires=(SourceRequirement.TWO_INTERIOR_LOCATIONS,),
        camera=(CameraVerb.TRACKING, CameraVerb.PUSH_IN),
        freeze_risk=RiskLevel.LOW,
    ),
    Device(
        device_id="scale_warp",
        family=DeviceFamily.REALITY_WARP,
        occluder_kind=OccluderKind.SOLID_OBJECT,
        entry=EntryMode.CAMERA_TRAVELS_INTO,
        requires=(SourceRequirement.DENSE_COLOURFUL_OBJECT,),
        camera=(CameraVerb.PUSH_IN,),
        dissolve_risk=RiskLevel.LOW,
        freeze_risk=RiskLevel.MEDIUM,
    ),
    Device(
        device_id="zoom_out_reveal",
        family=DeviceFamily.CAMERA_MOTION,
        occluder_kind=OccluderKind.SOLID_OBJECT,
        entry=EntryMode.CAMERA_TRAVELS_INTO,
        requires=(SourceRequirement.CIRCULAR_ELEMENT,),
        camera=(CameraVerb.PULL_OUT,),
        freeze_risk=RiskLevel.MEDIUM,
    ),
    Device(
        device_id="locked_element_wipe",
        family=DeviceFamily.OBJECT_OCCLUSION,
        occluder_kind=OccluderKind.SOLID_OBJECT,
        entry=EntryMode.FROM_FRAME_EDGE,
        requires=(SourceRequirement.LOCKABLE_EMBLEM,),
        camera=(CameraVerb.TRUCK_LEFT,),
    ),
    # Retained so a selector can reject them EXPLICITLY rather than silently omitting them —
    # the same reason OccluderKind keeps PARTICLE and LIGHT for V1 to name. Their families are
    # now nameable too, so `banned` is derived rather than flagged.
    Device(
        device_id="confetti_particles",
        family=DeviceFamily.PARTICLE,
        occluder_kind=OccluderKind.PARTICLE,
        dissolve_risk=RiskLevel.HIGH,
    ),
    Device(
        device_id="light_bloom",
        family=DeviceFamily.EFFECT,
        occluder_kind=OccluderKind.LIGHT,
        dissolve_risk=RiskLevel.HIGH,
    ),
)

DEVICES_BY_ID: dict[str, Device] = {d.device_id: d for d in DEVICE_LIBRARY}

#: Family used for a deliberate hard cut. A time jump needs no device and no occluder, and
#: V7 counts every clip's family, so the cut needs a family of its own rather than borrowing
#: one and eating into another device's 35% share.
HARD_CUT_FAMILY = DeviceFamily.TEMPORAL

#: Object-noun vocabulary that satisfies each requirement. Data, matched against
#: `PhotoFacts.objects` word-by-word — never a substring test, which is how "hand" matched
#: "handbag" in the deferred-rule matcher before it was fixed.
REQUIREMENT_KEYWORDS: dict[SourceRequirement, tuple[str, ...]] = {
    SourceRequirement.FABRIC: (
        "coat", "apron", "scarf", "curtain", "flag", "cloth", "tablecloth",
        "banner", "jacket", "towel", "shawl", "sheet",
    ),
    SourceRequirement.LIQUID_SOURCE: (
        "milk", "jug", "carton", "glass", "cup", "bottle", "pitcher",
        "yoghurt", "coffee", "water", "juice", "kettle",
    ),
    SourceRequirement.VAPOUR_SOURCE: (
        "sky", "steam", "cloud", "clouds", "smoke", "mist", "fog", "vapour",
    ),
    SourceRequirement.HELD_OBJECT: (
        "tray", "box", "crate", "plate", "clipboard", "cake", "bag", "carton", "basket",
    ),
    SourceRequirement.ARCHITECTURAL_EDGE: (
        "wall", "door", "doorway", "doorframe", "partition", "pillar", "column",
        "window", "gate", "shelving", "corridor",
    ),
    SourceRequirement.DENSE_COLOURFUL_OBJECT: (
        "cake", "flowers", "bouquet", "fruit", "balloons", "packaging", "display",
    ),
    SourceRequirement.CIRCULAR_ELEMENT: (
        "porthole", "clock", "wheel", "plate", "lamp", "drum", "tank", "vat",
    ),
    SourceRequirement.LOCKABLE_EMBLEM: (
        "logo", "emblem", "sign", "badge", "banner", "signage",
    ),
}

#: Settings a corridor walk-through can physically join. Two *outdoor* locations cannot be
#: connected by walking through a door.
INTERIOR_SETTINGS: frozenset[str] = frozenset(
    {
        "restaurant", "production_hall", "office", "kitchen", "corridor", "warehouse",
        "lobby", "hall", "dairy", "factory", "canteen", "laboratory", "meeting_room",
        "showroom", "studio", "shop",
    }
)


def _object_tokens(objects: tuple[str, ...]) -> dict[str, str]:
    """Map each significant word of every object description back to that description.

    Keeping the full description as the value is what lets `source_object` stay verbatim
    analysis output ("white visitor coat") while the *match* happens on a single word
    ("coat").
    """
    out: dict[str, str] = {}
    for obj in objects:
        for word in obj.lower().replace("-", " ").split():
            out.setdefault(word.strip(",.()"), obj)
    return out


def satisfied_requirements(
    from_facts: PhotoFacts, to_facts: PhotoFacts
) -> frozenset[SourceRequirement]:
    """Which requirements the two photos actually support."""
    words = _object_tokens(from_facts.objects) | _object_tokens(to_facts.objects)
    met: set[SourceRequirement] = set()

    for req, keywords in REQUIREMENT_KEYWORDS.items():
        if any(k in words for k in keywords):
            met.add(req)

    # An eyeline is the sanctioned motivation for a whip pan (docs/02 §3), so the
    # requirement is a visible person to look — never a line of dialogue.
    if from_facts.visible_people or to_facts.visible_people:
        met.add(SourceRequirement.MOTIVATING_GESTURE)

    if (
        from_facts.setting != to_facts.setting
        and from_facts.setting in INTERIOR_SETTINGS
        and to_facts.setting in INTERIOR_SETTINGS
    ):
        met.add(SourceRequirement.TWO_INTERIOR_LOCATIONS)

    return frozenset(met)


def is_emittable(text: str) -> bool:
    """Is this analysis string safe to copy into a spec?

    Two ways a verbatim copy can be unsafe, both of them the vision model's word choice
    rather than any section's:

      * a banned verb (V6 now scans `occluder.source_object` — "milk carton he is talking
        over" compiles to fabricated speech with no action mentioning it), and
      * a descriptor long enough to be a sentence (V12's 8-word cap).

    Copying is still the rule; screening what gets copied is not authoring.
    """
    return find_banned_verb(text) is None and len(text.split()) <= MAX_DESCRIPTOR_WORDS


def source_object_for(
    device: Device, from_facts: PhotoFacts, to_facts: PhotoFacts
) -> str:
    """The verbatim analysis description this device's occluder is built from.

    Prefers a description that is safe to emit, then falls back to the setting — for a device
    with no object requirement (a whip pan's blur is native to the room) and for the case where
    every matching description carries a verb or runs to a sentence. Never composes a phrase of
    its own.
    """
    # Screen BEFORE building the token map, not after: "coat" must fall through to "white coat"
    # rather than binding to a tainted "coat the man is talking over" and then vanishing.
    emittable = tuple(
        obj for obj in (*from_facts.objects, *to_facts.objects) if is_emittable(obj)
    )
    words = _object_tokens(emittable)
    for req in device.requires:
        for keyword in REQUIREMENT_KEYWORDS.get(req, ()):
            if keyword in words:
                return words[keyword]
    return from_facts.setting


def eligible_devices(
    from_facts: PhotoFacts,
    to_facts: PhotoFacts,
    *,
    identity_change: bool = False,
    connective_object: str | None = None,
) -> tuple[Device, ...]:
    """Devices that fit these two photos, safest first.

    `identity_change` narrows to the identity-safe families rather than leaving V8 to reject
    the result: an in-view morph erased every head for 0.8s in clip 11, so the filter belongs
    at selection time.

    Ordering is deterministic — risk first, then a nudge for the film's connective object
    (a device motivated by the object that recurs through the film reads as intent rather
    than as a trick), then device_id.
    """
    met = satisfied_requirements(from_facts, to_facts)
    connective = (connective_object or "").lower()

    candidates = [
        d
        for d in DEVICE_LIBRARY
        if not d.banned
        and set(d.requires) <= met
        and (not identity_change or d.identity_safe)
    ]

    def sort_key(d: Device) -> tuple[int, int, str]:
        uses_connective = bool(
            connective and connective in source_object_for(d, from_facts, to_facts).lower()
        )
        return (d.risk_score, 0 if uses_connective else 1, d.device_id)

    return tuple(sorted(candidates, key=sort_key))


def devices_in_family(family: DeviceFamily) -> tuple[Device, ...]:
    return tuple(d for d in DEVICE_LIBRARY if d.family is family and not d.banned)


def banned_devices() -> tuple[Device, ...]:
    return tuple(d for d in DEVICE_LIBRARY if d.banned)
