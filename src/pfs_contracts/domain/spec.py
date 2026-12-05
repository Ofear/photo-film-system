"""The three specs.

Easy to conflate, so stated once:
  * TransitionSpec — the *creative intent*. Owned by the planner (S4), which never sees a file path.
  * ClipSpec      — the *resolved generation request*. Built by the generation worker (S6),
                    because only it knows whether the chain frame exists yet.
  * ClipContext   — everything the compiler (S5) needs besides the spec.

If the planner ever touches a Path, or the compiler ever chooses a device, the boundary has leaked.
"""

from __future__ import annotations

from pathlib import Path

from pydantic import BaseModel, ConfigDict, Field, model_validator

from .enums import (
    AmbienceKind,
    BrightnessClass,
    ClipRole,
    CoverageMode,
    DeviceFamily,
    EntryMode,
    GenMode,
    OccluderKind,
)
from .policy import PolicyPack
from .values import ActionPhase, CameraMove, ConstraintSet, Frozen, PersonFacts, Prop


class Occluder(Frozen):
    """What covers the lens during the change.

    A scene change needs SOLID matter in motion. Light, colour, atmosphere and "the world
    transforms" all get read as blending — that failure was hit four times from four
    different directions in the reference project.
    """

    kind: OccluderKind
    source_object: str  # must be plausible in the source photos ("white visitor coat")
    entry: EntryMode
    brightness_class: BrightnessClass
    coverage: CoverageMode = CoverageMode.FULL_FRAME


class PersonAction(Frozen):
    """One named, continuing, NON-VERBAL action.

    `action` is validated against a banned-verb list (V6). Animating a real colleague
    appearing to speak is fabrication in the same class as inventing a face.

    Set `covers_group` when `who` addresses the remainder collectively rather than one
    person ("everyone stays in motion — shoulders shifting, one adjusting his hair").
    Every reference prompt for a crowded photo used exactly this shape: a few individuals
    named, then one group clause so nobody is left without an action to hold.
    """

    who: str
    action: str
    continues_to_end: bool = True
    covers_group: bool = False


class TransitionSpec(BaseModel):
    """Creative intent for one clip. Model-agnostic and prose-free.

    Immutable, like every other contract type. A repair produces a NEW spec via
    `model_copy(update=...)` so the result is re-validated and the original stays on
    record — in-place mutation would both skip validation and destroy the audit trail
    of what the planner actually proposed.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    from_photo: str
    to_photo: str
    role: ClipRole
    duration_s: int
    device_family: DeviceFamily
    occluder: Occluder | None
    camera: list[CameraMove] = Field(default_factory=list)
    people_actions: list[PersonAction] = Field(default_factory=list)
    phases: list[ActionPhase] = Field(default_factory=list)
    props_entering: list[Prop] = Field(default_factory=list)
    #: WHICH ambience — planning intent, reviewable at Gate B. The compiler turns it into the
    #: `overall_soundscape:` sentence. `soundscape` stays for now because no compiler reads the
    #: structured form yet; once they all do, the free-text field goes and this becomes required.
    #: Ruled after S4's CCR (planning-soundscape-is-shared-not-s5-only).
    soundscape_kind: AmbienceKind | None = None
    soundscape: str = ""
    constraints: ConstraintSet = Field(default_factory=ConstraintSet)
    effect_budget_s: float = 1.0

    #: rule_id -> USER justification. The planner may never populate this; only a human at
    #: Gate B can, and only for rules marked overridable. Otherwise invariants decay into
    #: suggestions.
    overrides: dict[str, str] = Field(default_factory=dict)

    #: Objects the opening description claims are present. V11 checks these against the
    #: resolved first frame rather than against the source photo.
    opening_claims: list[str] = Field(default_factory=list)

    #: Reference-image asset ids. **Non-empty means this clip is SCRIPTED**: it is generated in
    #: `GenMode.REFERENCE` from a written scene plus these images, not chained between two
    #: photos. Empty — the default — leaves every existing spec meaning exactly what it did.
    #:
    #: A scripted clip cannot chain, and that is a vendor rule rather than a choice: reference
    #: roles and `first_frame`/`last_frame` are mutually exclusive on H3, so a reference clip has
    #: no anchor on either side (measured 8.39 / 19.62 joins without them, against 2.14 / 10.63
    #: with). `docs/ccr/reference-mode-and-anchors-cannot-both-exist.md`. So every scripted clip
    #: is a segment head, and a scripted film is a set of cuts the assembler joins.
    reference_asset_ids: tuple[str, ...] = ()

    #: The subset of `reference_asset_ids` that fix WHO is in the shot — a face, a person.
    #: Always the FIRST entries of `reference_asset_ids`, so prose can name them as "Image 1"
    #: and up without counting.
    #:
    #: Separate from the rest because the instruction differs. A look reference says "this is the
    #: kind of room"; an identity reference says "this is the same person, do not invent another
    #: face". Six scenes generated independently produce six different women unless something
    #: says otherwise, and a teaser that follows one coordinator cannot survive that.
    #:
    #: `PlatformInvariants.REQUIRE_RIGHTS_ATTESTATION` is what covers a real person's likeness
    #: arriving here. It records who asserted the right, and it does not judge.
    identity_asset_ids: tuple[str, ...] = ()

    #: True when this scene is meant to read as a direct continuation of the one before it,
    #: rather than as a separate moment. Affects the PROSE only for now: the compiler names what
    #: must stay identical across the join. It does NOT yet pass the previous scene's video as a
    #: `reference_video`, which is the stronger form and is possible — both are reference-family
    #: roles, so they may be sent together.
    continues_previous: bool = False

    #: The written scene, **verbatim from whoever wrote it**. Same category as `soundscape`: a
    #: copy of an input, not prose this system composed. It is here so a scripted clip needs no
    #: second plumbing route — it flows through the planner, the graph, the spec store and Gate B
    #: exactly like any other spec.
    #:
    #: A scripted clip carries no `occluder`, no `device_family` choice and no hand-built
    #: `camera`/`people_actions`/`phases`, and that is the point of it. Those fields exist
    #: because a transition between two photographs has a small number of mechanisms that work
    #: and a long list that fail. A written scene is not that problem. `H3ScriptCompiler` reads
    #: these words and works out the shot; the three prose gates still decide what may leave.
    scene_text: str = ""

    @property
    def is_scripted(self) -> bool:
        """Reference mode, from a written scene. Read this rather than testing the fields, so
        the meaning lives in one place.

        Either half is enough. A scene can be words with no reference image — a dark minimal
        card genuinely has nothing to reference — or reference images with no words, when the
        images say it all.
        """
        return bool(self.scene_text) or bool(self.reference_asset_ids)

    @model_validator(mode="after")
    def _hard_cut_has_no_occluder(self) -> TransitionSpec:
        if self.role is ClipRole.HARD_CUT and self.occluder is not None:
            raise ValueError("a HARD_CUT must not define an occluder")
        return self

    @model_validator(mode="after")
    def _identity_references_lead(self) -> TransitionSpec:
        """Identity images are the first entries of `reference_asset_ids`.

        Enforced rather than assumed because the PROSE counts on it: the identity clause names
        "Image 1" and up, and the model is given the images in list order. An identity image
        sitting third would be locked to by a clause pointing at a look reference.
        """
        if self.identity_asset_ids:
            lead = self.reference_asset_ids[: len(self.identity_asset_ids)]
            if lead != self.identity_asset_ids:
                raise ValueError(
                    f"identity_asset_ids must be the first entries of reference_asset_ids; "
                    f"got identity={self.identity_asset_ids} but references start {lead}"
                )
        return self

    @model_validator(mode="after")
    def _a_scripted_clip_is_one_scene(self) -> TransitionSpec:
        """`from_photo == to_photo` for a scripted clip, and this is load-bearing rather than
        tidy.

        Two QC metrics read exactly that comparison to decide whether a clip changes scene:
        `metrics.dissolve._is_scene_change` and `metrics.coverage.is_exempt`. One written scene
        does NOT change scene inside itself, so both must exempt it — and they already do, for
        free, as long as the two ids agree. Letting them differ would arm the dissolve check
        against a clip that has no occluder to find, which is a blocking finding on correct work.
        """
        if self.is_scripted and self.from_photo != self.to_photo:
            raise ValueError(
                f"a scripted clip is one scene, so from_photo and to_photo must both name it; "
                f"got {self.from_photo!r} -> {self.to_photo!r}"
            )
        return self

    @property
    def total_phase_seconds(self) -> float:
        return sum(p.approx_seconds for p in self.phases)


class ClipSpec(BaseModel):
    """What a VideoModel is asked to generate.

    `first_frame` is the RESOLVED anchor — the previous clip's real extracted last frame
    when chained, which is what turns a 12-point join into a 2.6-3.7 one.
    """

    model_config = ConfigDict(extra="forbid")

    clip_id: str
    transition: TransitionSpec
    resolution: str
    duration_s: int
    mode: GenMode
    first_frame: Path | None = None
    last_frame: Path | None = None
    reference_video: Path | None = None
    reference_images: list[Path] = Field(default_factory=list)

    @model_validator(mode="after")
    def _modes_are_exclusive(self) -> ClipSpec:
        """Mode exclusivity is a hard API constraint on H3, not a style preference:
        'reference mode cannot be mixed with first_frame/middle_frame/last_frame; choose one'.
        Catching it here means every adapter inherits the check."""
        keyframe = self.first_frame is not None or self.last_frame is not None
        reference = self.reference_video is not None or bool(self.reference_images)
        if self.mode is GenMode.KEYFRAME and reference:
            raise ValueError("KEYFRAME mode cannot carry reference_video/reference_images")
        if self.mode is GenMode.REFERENCE and keyframe:
            raise ValueError("REFERENCE mode cannot carry first_frame/last_frame")
        if self.mode is GenMode.KEYFRAME and not keyframe:
            raise ValueError("KEYFRAME mode requires at least one of first_frame/last_frame")
        return self


class ClipContext(BaseModel):
    """Ambient facts a compiler needs that are not creative intent."""

    model_config = ConfigDict(extra="forbid")

    #: `(index, total)`, **1-BASED** — the film's first clip is `(1, n)`. Stated because it was
    #: not: a caller passing the 0-based `PlannedClip.ordinal` let a chained clip compile with no
    #: resolved opening, which is a false PASS on the rule `prev_clip_ending` exists to enforce.
    position_in_film: tuple[int, int]
    policy: PolicyPack
    locale: str = "en"

    #: False only for a clip that opens a chain — the first clip of every segment. Such a clip is
    #: generated FROM ITS SOURCE PHOTO by design, so it has no previous ending to describe, and
    #: making it wait for one would serialize the segments S6 fans out in parallel.
    #:
    #: The planner already decides this (`PlannedClip.chains_from_previous`,
    #: `SegmentPlan.boundary_kind`); before this field the compiler had to infer it from
    #: `position_in_film` and refused legitimate segment starts. Defaults True so no existing
    #: construction changes meaning.
    chains_from_previous: bool = True

    #: A description of how the PREVIOUS clip actually ended. The compiler must describe the
    #: opening from this, not from the source photo — the model invents details otherwise
    #: (19b landed a man holding a wooden plaque that was never in the original).
    prev_clip_ending: str | None = None
    resolved_first_frame_people: tuple[PersonFacts, ...] = ()
