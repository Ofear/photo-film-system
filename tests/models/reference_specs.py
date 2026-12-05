"""The reference project's accepted clips, expressed as `TransitionSpec`s.

Each spec here is a reconstruction of what the planner *would have emitted* for a clip the
user actually accepted, taken from the prompt as sent
(the private prompt scripts `clip{15,17,20,22c}.py`) and the playbook's G1/G2/G3/G5
entries. The test that consumes them asserts the compiler reproduces those prompts
**semantically** — the load-bearing clauses, not the wording — because a string-equality test
against non-deterministic prose would either be untrue or would freeze the compiler forever.

Four clips, chosen because each pins a different mechanism:

  * `clip_15` — the first zero-freeze clip. The recipe in full: 5s, an action per visible
    person, a landing described as ongoing.
  * `clip_17` — the best transition in the film. Motion blur, motivated by an eyeline.
  * `clip_20` — the object-from-outside-frame pattern. Its coat worked where clip 19's
    asserted carton did not exist, twice.
  * `clip_22c` — the user's own fix, and the clip with no people in it at all.
"""

from __future__ import annotations

from pfs_contracts.domain.enums import (
    Amplitude,
    BrightnessClass,
    CameraVerb,
    ClipRole,
    CoverageMode,
    DeviceFamily,
    EntryMode,
    OccluderKind,
    Speed,
)
from pfs_contracts.domain.policy import BRAND_DAIRY
from pfs_contracts.domain.spec import ClipContext, Occluder, PersonAction, TransitionSpec
from pfs_contracts.domain.values import ActionPhase, CameraMove, ConstraintSet


def clip_15_spec() -> TransitionSpec:
    """Partition-wall edge, img78 -> img83. 5s, accepted, zero freeze."""
    return TransitionSpec(
        from_photo="img78",
        to_photo="img83",
        role=ClipRole.BODY,
        duration_s=5,
        device_family=DeviceFamily.ARCHITECTURAL,
        occluder=Occluder(
            kind=OccluderKind.ARCHITECTURAL_EDGE,
            source_object="a partition wall",
            entry=EntryMode.NATIVE_TO_SCENE,
            brightness_class=BrightnessClass.NEUTRAL,
            coverage=CoverageMode.FULL_FRAME,
        ),
        camera=[
            CameraMove(
                verb=CameraVerb.ARC,
                amplitude=Amplitude.MEDIUM,
                speed=Speed.MODERATE,
                ordinal=0,
                note="arc right around the group",
            )
        ],
        people_actions=[
            PersonAction(
                who="the man in the centre in a grey basketball t-shirt",
                action="grins broadly and lifts the chocolate-coated ice cream bar up beside "
                "his head in a small salute",
                continues_to_end=False,
            ),
            PersonAction(
                who="the colleague on his left",
                action="laughs with his head tipped back",
                continues_to_end=False,
            ),
            PersonAction(
                who="a third",
                action="leans across the table and picks up a gold-foil-wrapped treat",
                continues_to_end=False,
            ),
            PersonAction(who="cups", action="still lowering"),
            PersonAction(who="shoulders", action="still shifting"),
            PersonAction(who="one", action="still laughing", covers_group=True),
        ],
        soundscape=(
            "Close warm party ambience of overlapping laughter and movement, crackling foil, "
            "footsteps and shifting chairs as the camera travels, the light knock of cups "
            "meeting, then continuing laughter"
        ),
        constraints=ConstraintSet(policy_bans=BRAND_DAIRY.content_bans),
        effect_budget_s=1.0,
    )


def clip_17_spec() -> TransitionSpec:
    """The whip pan, img15 -> img125. The only device clean on dissolve, dead hold and freeze."""
    return TransitionSpec(
        from_photo="img15",
        to_photo="img125",
        role=ClipRole.BODY,
        duration_s=5,
        device_family=DeviceFamily.CAMERA_MOTION,
        occluder=Occluder(
            kind=OccluderKind.MOTION_BLUR,
            source_object="the smeared field, sky and shade structures",
            entry=EntryMode.NATIVE_TO_SCENE,
            brightness_class=BrightnessClass.NEUTRAL,
            coverage=CoverageMode.FULL_FRAME,
        ),
        camera=[
            CameraMove(
                verb=CameraVerb.WHIP_PAN,
                amplitude=Amplitude.LARGE,
                speed=Speed.VERY_FAST,
                ordinal=0,
                note="whip to the right, following his look",
            )
        ],
        people_actions=[
            PersonAction(
                who="the horse", action="tosses its head and shifts a hoof", continues_to_end=False
            ),
            PersonAction(
                who="the rider",
                action="leans forward and pats its neck",
                continues_to_end=False,
            ),
            PersonAction(
                who="the standing man",
                action="lowers his raised thumb and turns to look off to the right",
                continues_to_end=False,
            ),
            PersonAction(who="the platter", action="lifting slightly higher"),
            PersonAction(who="two of the men", action="adjusting their grip"),
            PersonAction(
                who="the crouching man", action="shifting his weight and grinning"
            ),
            PersonAction(who="jackets", action="stirring in the wind", covers_group=True),
        ],
        soundscape=(
            "Open field tone with wind, distant birds and the horse's breath and hoof on "
            "grass, a hard rush of air across the whip, then the flatter industrial yard tone "
            "of the dairy — wind across concrete, a distant compressor hum, boots shifting on "
            "paving, and warm laughter"
        ),
        constraints=ConstraintSet(policy_bans=BRAND_DAIRY.content_bans),
        effect_budget_s=1.0,
    )


def clip_20_spec() -> TransitionSpec:
    """The white cloth wipe, img147 -> img129. Peak brightness 213; coverage confirmed."""
    return TransitionSpec(
        from_photo="img147",
        to_photo="img129",
        role=ClipRole.BODY,
        duration_s=6,
        device_family=DeviceFamily.OBJECT_OCCLUSION,
        occluder=Occluder(
            kind=OccluderKind.CLOTH,
            source_object="a folded white disposable visitor coat",
            entry=EntryMode.FROM_FRAME_EDGE,
            brightness_class=BrightnessClass.BRIGHT,
            coverage=CoverageMode.FULL_FRAME,
        ),
        camera=[
            CameraMove(
                verb=CameraVerb.PUSH_IN,
                amplitude=Amplitude.SMALL,
                speed=Speed.SLOW,
                ordinal=0,
                note="push in on the table, coat enters from the right",
            ),
            CameraMove(
                verb=CameraVerb.PULL_OUT, amplitude=Amplitude.MEDIUM, speed=Speed.MODERATE, ordinal=1
            ),
            CameraMove(
                verb=CameraVerb.PEDESTAL_DOWN,
                amplitude=Amplitude.MEDIUM,
                speed=Speed.MODERATE,
                ordinal=1,
                note="down to group height",
            ),
        ],
        people_actions=[
            PersonAction(
                who="a man at the left",
                action="holds a flat wooden plaque while a colleague keeps an arm around his "
                "shoulder",
                continues_to_end=False,
            ),
            PersonAction(
                who="one", action="leans in over the fruit", continues_to_end=False
            ),
            PersonAction(
                who="one", action="turns her head to look down the table", continues_to_end=False
            ),
            PersonAction(who="shoulders", action="shifting"),
            PersonAction(who="one", action="adjusting his hairnet"),
            PersonAction(who="a hand", action="landing on a colleague's shoulder"),
            PersonAction(who="grins", action="widening across the group", covers_group=True),
        ],
        phases=[
            ActionPhase(description="the room is established and the camera pushes in", approx_seconds=2.0),
            ActionPhase(description="the coat billows open and fills the frame", approx_seconds=1.0),
            ActionPhase(description="the coat sweeps away and the group is revealed", approx_seconds=3.0),
        ],
        soundscape=(
            "The full warm tone of a large gathering in a bright room — many low layered "
            "voices, laughter, chairs shifting and plates set down on wood — then the sharp "
            "snap and soft rustle of fabric shaken open close to the lens, opening into the "
            "harder echoing acoustic of a tiled entrance hall"
        ),
        constraints=ConstraintSet(policy_bans=BRAND_DAIRY.content_bans),
        effect_budget_s=1.0,
    )


def clip_22c_spec() -> TransitionSpec:
    """Climb through a cloud, house -> better sky. The user's own fix, and his word: "perfect".

    No people in it at all, which is why it exercises the no-people landing.
    """
    return TransitionSpec(
        from_photo="dairycohouse",
        to_photo="bettersky",
        role=ClipRole.BODY,
        duration_s=6,
        device_family=DeviceFamily.ENVIRONMENT,
        occluder=Occluder(
            kind=OccluderKind.VAPOUR,
            source_object="a low bank of soft golden-lit cloud",
            entry=EntryMode.CAMERA_TRAVELS_INTO,
            brightness_class=BrightnessClass.BRIGHT,
            coverage=CoverageMode.FULL_FRAME,
        ),
        camera=[
            CameraMove(verb=CameraVerb.PEDESTAL_UP, amplitude=Amplitude.LARGE, speed=Speed.MODERATE, ordinal=0),
            CameraMove(verb=CameraVerb.TILT_UP, amplitude=Amplitude.MEDIUM, speed=Speed.MODERATE, ordinal=0),
        ],
        phases=[
            ActionPhase(description="the house and hill sink out through the bottom of frame", approx_seconds=2.0),
            ActionPhase(description="the camera rises into the underside of the cloud bank", approx_seconds=2.0),
            ActionPhase(description="the camera emerges into the clear upper sky and finds the emblem", approx_seconds=2.0),
        ],
        soundscape=(
            "Open air on a hillside — wind through long grass, leaves stirring, distant birds "
            "— rising into a fuller rush of moving air as the camera climbs into the cloud, "
            "muffling briefly inside the vapour, then opening out into the thin clean high "
            "wind of the upper sky"
        ),
        constraints=ConstraintSet(policy_bans=BRAND_DAIRY.content_bans),
        effect_budget_s=1.0,
    )


def context(
    index: int, total: int = 23, *, prev_clip_ending: str | None = None
) -> ClipContext:
    """A `ClipContext` for a mid-film clip, with the resolved ending it must compile from."""
    return ClipContext(
        position_in_film=(index, total),
        policy=BRAND_DAIRY,
        prev_clip_ending=prev_clip_ending or "the previous clip's real final frame",
    )


#: (name, spec factory, prev-clip ending as actually chained). The endings paraphrase the
#: `chain_clip_*.png` frames the reference run extracted with ffmpeg.
ACCEPTED_CLIPS = (
    (
        "clip_15",
        clip_15_spec,
        "three colleagues stood close around the blue-clothed snack table in warm indoor light",
    ),
    (
        "clip_17",
        clip_17_spec,
        "a buckskin horse on the grass with one man in the saddle and a second at its shoulder",
    ),
    (
        "clip_20",
        clip_20_spec,
        "about eighteen staff around the long wooden Rosh Hashana table crowded with platters "
        "of pomegranates, apples and pastries",
    ),
    (
        "clip_22c",
        clip_22c_spec,
        "a small blue-and-white striped house alone on a green rise under a pale cirrus sky",
    ),
)
