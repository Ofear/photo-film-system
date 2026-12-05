"""The planner: a curated photo set in, a validated route of `TransitionSpec`s out.

Everything this section owns meets here — route order, segment boundaries, the beat grid,
duration quantization, device selection and variety enforcement. Three properties are
load-bearing:

1. **It emits structure, never prose.** Every string in the output is either an enum value or
   a verbatim copy of analysis output. S5 owns every word a model ever reads.
2. **It uses `validate_static` as its own oracle.** `plan()` runs every STATIC rule over each
   spec as it builds it and raises rather than returning a plan that Gate B would reject.
   Planning that emits violations is planning that failed, and a self-check is cheap when the
   alternative is discovering it after the user approves a quote.
3. **It never self-overrides.** `TransitionSpec.overrides` is only ever written to carry a
   decision a *human* made — a `JoinChoice` they marked `acknowledged` — never one the planner
   reached on its own. A planner that could write to it for its own convenience turns every
   invariant into a suggestion (docs/02 §3).

**It proposes; it does not decide.** Two things follow, and they are the whole shape of this
module's relationship with the user:

* Where nothing legal is left, it puts forward its least-bad option carrying a `Violation` on
  `PlannedClip.advisories` rather than raising. The old `PlanningInfeasible` was not an escalation,
  it was a dead end (`AC-M2-19`).
* Where the user has supplied a `photo_order` or a `JoinChoice`, theirs is used **verbatim** — no
  eligibility filter, no variety check — and every objection the rules have is still computed and
  reported so the screen can show it (`AC-M2-17`, `AC-M2-18`). Keep every detector, change only the
  verdict.
"""

from __future__ import annotations

from collections.abc import Sequence
from itertools import pairwise

from pfs_contracts.domain import (
    BeatGrid,
    CameraMove,
    Capabilities,
    ClipRole,
    ConstraintSet,
    DeviceFamily,
    PhotoFacts,
    PolicyPack,
    Prop,
    TransitionSpec,
    Violation,
)
from pfs_contracts.validation import PlanContext, validate_static
from pfs_contracts.validation.rules import VARIETY_WINDOW

from ._base import Frozen
from .actions import build_people_actions, build_phases, partition_descriptors
from .ambience import resolve_ambience
from .beats import DurationPlan, plan_durations, section_boundary_clips
from .devices import (
    DEVICES_BY_ID,
    HARD_CUT_FAMILY,
    Device,
    RiskLevel,
    eligible_devices,
    source_object_for,
)
from .route import is_identity_change, order_photos, pick_connective_object
from .segments import (
    MAX_CLIPS_PER_SEGMENT,
    Segment,
    longest_segment,
    place_boundaries,
    segment_of_clip,
)
from .variety import VarietyTracker, family_shares


class PlanningError(RuntimeError):
    """The planner produced something its own validator rejects. A bug, not a user error."""

    def __init__(self, clip_ordinal: int, violations: Sequence[Violation]) -> None:
        detail = "; ".join(f"{v.rule_id}: {v.message}" for v in violations)
        super().__init__(f"clip {clip_ordinal} violates {detail}")
        self.clip_ordinal = clip_ordinal
        self.violations = tuple(violations)


class PlanningInfeasible(RuntimeError):
    """**No longer raised.** Kept so a caller that still catches it keeps compiling.

    It used to mean "no device fits the pair and the variety window blocks a hard cut as well",
    and it was described as an escalation to a human. It was not one — it was a dead end: no
    route, no film, and nothing for that human to act on. Measured on both real and maximally
    rich synthetic photos, it fired by the fourth clip of any route where consecutive photos hold
    different people, which is very nearly every employee film
    (`docs/ccr/planning-identity-change-routes-are-unplannable.md`).

    The planner proposes now (`AC-M2-19`). Where nothing legal is left it takes the safest device
    that fits the two photos, records a `Violation` on `PlannedClip.advisories` saying which rule
    that spent, and leaves the choice to the user at Gate B.
    """


#: Rules the planner may knowingly break when a corpus leaves it no legal option.
#:
#: V7 alone, and the boundary is not arbitrary. V7 is *taste* — "vary the family, not just the
#: prop" — and taste is the user's to spend. Every other STATIC rule is about the clip being
#: honest: not a dissolve, not a fabricated prop, not a morphed face. A proposal that is
#: dishonest is not worth proposing, so those still raise `PlanningError`.
SPENDABLE_RULE_IDS: frozenset[str] = frozenset({"V7"})


def _split_forced_violations(
    violations: Sequence[Violation], *, forced: bool
) -> tuple[tuple[Violation, ...], tuple[Violation, ...]]:
    """Split into (advisories the planner may carry, violations that are still a bug).

    `forced=False` means the planner had a legal option and picked something that violates
    anyway — that is the planner disagreeing with its own oracle, which is the bug
    `validate_static`-as-self-check exists to catch. Nothing is spendable in that case.
    """
    if not forced:
        return (), tuple(violations)
    spent = tuple(v for v in violations if v.rule_id in SPENDABLE_RULE_IDS)
    real = tuple(v for v in violations if v.rule_id not in SPENDABLE_RULE_IDS)
    return spent, real


#: What a user's acknowledgement is recorded as when they keep a choice a rule objects to.
#:
#: `TransitionSpec.overrides` is `rule_id -> justification`, and the justification became optional
#: this session — the owner's words: *"why should I explain to a system, who cares? button as
#: `understood` is enough"*. So the value is this constant rather than empty string: empty would be
#: indistinguishable from a missing key in some readers, and a sentence would be a justification
#: nobody wrote.
ACKNOWLEDGED = "understood"


class JoinChoice(Frozen):
    """The user's transition for one join, from the storyboard editor (`AC-M2-17`).

    **Keyed by the two photos, not by clip ordinal.** A user who reorders the photos shifts every
    ordinal, so ordinal-keyed choices would silently reattach to the wrong joins — the class of bug
    that produces a film that plays and is wrong. The pair of photo ids *is* the join's identity.
    """

    from_photo: str
    to_photo: str
    #: `None` means a deliberate hard cut, which is a legitimate choice and uses no device.
    device_id: str | None
    #: True once the user has seen the warnings for this choice and kept it. Until then the
    #: violations are reported un-overridden, because the screen has to show them *before* the
    #: button is pressed — that is the whole point of the button.
    acknowledged: bool = False


class PlanRequest(Frozen):
    """Everything the planner needs. Note the absence of any `Path`."""

    photos: tuple[PhotoFacts, ...]
    beat_grid: BeatGrid
    caps: Capabilities
    target_runtime_s: float | None = None
    policy: PolicyPack | None = None
    opener_photo_id: str | None = None
    #: An end card is the one place a frozen tail is CORRECT (QC suppresses freeze metrics
    #: for it), so it is opt-in rather than assumed.
    end_card: bool = False
    max_clips_per_segment: int = MAX_CLIPS_PER_SEGMENT
    has_on_image_text: bool = False

    # -- the storyboard editor's two inputs (`AC-M2-17`) -------------------- #

    #: The user's own running order, as photo ids. Empty means "you decide", which is the default
    #: and what `order_photos` is for. Non-empty is used **verbatim** — the point of the editor is
    #: that the user's order wins, so this is not a hint to be re-optimised. Mutually exclusive
    #: with `opener_photo_id` in practice: pinning an opener is the cheap version of this.
    photo_order: tuple[str, ...] = ()
    #: The user's per-join transition choices. Absent joins keep the planner's proposal, so a user
    #: who changes one transition out of twenty-three does not have to restate the other twenty-two.
    join_choices: tuple[JoinChoice, ...] = ()


class PlannedClip(Frozen):
    """One clip of the route. `spec` has already passed every STATIC rule."""

    ordinal: int
    segment_ordinal: int
    device_id: str | None  # None for a deliberate hard cut: a cut uses no device
    spec: TransitionSpec
    start_s: float
    #: False for the first clip of every segment — that is what a boundary *means*, and it is
    #: what lets S6 fan the segments out in parallel.
    chains_from_previous: bool
    resolution_hint: str
    #: Device flags QC must honour, as tokens. `judge_on_progressive_buildup` is the canary:
    #: a cloud interior peaks ~201 against cloth's 213 and a naive brightness threshold would
    #: reject the clip the reference user called "perfect".
    qc_notes: tuple[str, ...] = ()

    #: Rules this clip breaks because the corpus left no legal option, carried so Gate B can show
    #: them and the user can accept or change the transition (`AC-M2-18`, `AC-M2-19`).
    #:
    #: The planner used to raise `PlanningInfeasible` here instead, which handed the user a dead
    #: end: no route, no film, and nothing to act on. It is a *proposer* now — it still never
    #: pretends the clip is clean, which is what these advisories are.
    advisories: tuple[Violation, ...] = ()

    #: True when this transition came from the user rather than from the planner. Kept so the
    #: storyboard can say "you chose this" instead of blaming the system for it, and so a re-plan
    #: can tell which joins it is still free to change.
    chosen_by_user: bool = False

    @property
    def needs_acknowledgement(self) -> bool:
        return bool(self.advisories) and not all(v.overridden for v in self.advisories)


class FilmPlan(Frozen):
    photo_order: tuple[str, ...]
    connective_object: str | None
    clips: tuple[PlannedClip, ...]
    segments: tuple[Segment, ...]
    duration_plan: DurationPlan
    #: Capability gaps and unreachable targets, for the operator and Gate B. Never for a model.
    warnings: tuple[str, ...] = ()

    @property
    def total_runtime_s(self) -> int:
        return sum(c.spec.duration_s for c in self.clips)

    @property
    def family_shares(self) -> dict[str, float]:
        return family_shares([c.spec.device_family for c in self.clips])

    @property
    def longest_segment_clips(self) -> int:
        return longest_segment(self.segments)


def _resolution_hint(caps: Capabilities, *, has_on_image_text: bool) -> str:
    """A hint, not a routing decision — S5's router owns the final choice per clip.

    Hebrew garbles at 768P and renders correctly at 2K, so any clip carrying on-image text
    forces the max resolution when the model says it must.
    """
    if not caps.resolutions:
        raise ValueError("caps.resolutions is empty")
    if has_on_image_text and caps.text_needs_max_res:
        if caps.price_per_second:
            return max(caps.resolutions, key=lambda r: caps.price_per_second.get(r, 0.0))
        return caps.resolutions[-1]
    return caps.resolutions[0]


def _capability_warnings(caps: Capabilities) -> list[str]:
    """Degrade loudly, never silently (docs/02 §1)."""
    out: list[str] = []
    if not caps.supports_chaining:
        out.append(
            "model cannot chain (no last_frame): falling back to reference mode; expect "
            "joins around 11.65 instead of 3"
        )
    if not caps.ref_video:
        out.append("model has no reference_video: style lock unavailable, expect look drift")
    if not caps.generates_audio:
        out.append("model generates no audio: assembly must synthesize or borrow ambience")
    return out


def _qc_notes(device: Device | None) -> tuple[str, ...]:
    if device is None:
        return ()
    notes: list[str] = []
    if device.judge_on_progressive_buildup:
        notes.append("judge_on_progressive_buildup")
    if device.dead_hold_if_dark:
        notes.append("dead_hold_risk_if_dark")
    if device.freeze_risk is RiskLevel.HIGH:
        notes.append("high_freeze_risk")
    return tuple(notes)


def _props_for(device: Device, source_object: str) -> tuple[Prop, ...]:
    """The occluder's own object, declared as a prop with the device's entry mode.

    Nothing is invented: `source_object` came out of analysis. `entry` is carried through
    verbatim so the deferred V10 check has something real to test — and when the resolved
    first frame turns out not to contain it, V10's auto-repair rewrites the entry to
    FROM_FRAME_EDGE, which is the fix that actually worked (clip 20's coat entered from the
    edge; clip 19's asserted carton never appeared at all).
    """
    if device.occluder_kind is None or not device.requires:
        return ()
    return (Prop(description=source_object, entry=device.entry),)


def _constraints(policy: PolicyPack | None) -> ConstraintSet:
    if policy is None:
        return ConstraintSet()
    return ConstraintSet(policy_bans=tuple(policy.content_bans))


def _role(
    ordinal: int, n_clips: int, *, is_hard_cut: bool, end_card: bool
) -> ClipRole:
    if is_hard_cut:
        return ClipRole.HARD_CUT
    if ordinal == 0:
        return ClipRole.OPENER
    if end_card and ordinal == n_clips - 1:
        return ClipRole.END_CARD
    return ClipRole.BODY


def _camera_moves(device: Device | None) -> tuple[CameraMove, ...]:
    if device is None:
        return ()
    return tuple(
        CameraMove(verb=verb, ordinal=i) for i, verb in enumerate(device.camera)
    )


def _apply_user_order(
    photos: Sequence[PhotoFacts], order: Sequence[str]
) -> tuple[PhotoFacts, ...]:
    """The user's running order, used verbatim — and checked, loudly.

    Every failure here is silent data loss if it is not raised: an unknown id means the client and
    the server disagree about which photos exist, a duplicate means a photo would appear twice, and
    an omission means a photo the user still has selected would vanish from their film without
    anyone saying so. None of those may be repaired by guessing.
    """
    by_id = {p.photo_id: p for p in photos}
    unknown = [pid for pid in order if pid not in by_id]
    if unknown:
        raise ValueError(f"photo_order names photos that are not in the selection: {unknown}")
    if len(set(order)) != len(order):
        seen: set[str] = set()
        dupes = sorted({pid for pid in order if pid in seen or seen.add(pid)})  # type: ignore[func-returns-value]
        raise ValueError(f"photo_order repeats a photo: {dupes}")
    missing = [pid for pid in by_id if pid not in set(order)]
    if missing:
        raise ValueError(
            f"photo_order omits {len(missing)} selected photo(s): {sorted(missing)}. "
            "Deselect them at Gate A rather than dropping them from the order, so the drop is "
            "recorded as a decision."
        )
    return tuple(by_id[pid] for pid in order)


def _index_choices(
    choices: Sequence[JoinChoice], photos: Sequence[PhotoFacts]
) -> dict[tuple[str, str], JoinChoice]:
    """Choices by (from_photo, to_photo), checked against the route they claim to be on.

    A repeated join is a client bug, not a merge. An unknown `device_id` is refused rather than
    substituted. And **a choice whose two photos are not next to each other in the route is
    refused, not dropped** — which is the check this function was missing.

    That last one is the same failure as the ones `_apply_user_order` already refuses, one step
    smaller: the user picked the transition this whole screen exists for, nothing objected, and the
    film does not have it. A choice keyed by a pair is only meaningful against a route, so the
    route has to be an argument here. Found by pointing the web app at the real API and diffing it
    against the mock, which refused what the real path accepted
    (`docs/ccr/api-error-bodies-and-a-silently-dropped-join-choice.md` §2).
    """
    adjacent = {(a.photo_id, b.photo_id) for a, b in pairwise(photos)}
    out: dict[tuple[str, str], JoinChoice] = {}
    for choice in choices:
        key = (choice.from_photo, choice.to_photo)
        if key in out:
            raise ValueError(f"two different choices given for the same join {key}")
        if choice.device_id is not None and choice.device_id not in DEVICES_BY_ID:
            raise ValueError(
                f"unknown device_id {choice.device_id!r} for join {key}; "
                f"known devices are {sorted(DEVICES_BY_ID)}"
            )
        if key not in adjacent:
            raise ValueError(
                f"join_choices names {key[0]!r} -> {key[1]!r}, which is not a join in this route: "
                f"these two photos are not next to each other. Send the order and the choices "
                f"together, or the choice would be accepted and then silently dropped."
            )
        out[key] = choice
    return out


class FilmPlanner:
    """Stateless. One instance can plan any number of films."""

    def plan(self, request: PlanRequest) -> FilmPlan:
        photos = (
            _apply_user_order(request.photos, request.photo_order)
            if request.photo_order
            else order_photos(request.photos, opener_photo_id=request.opener_photo_id)
        )
        if len(photos) < 2:
            raise ValueError("a film needs at least two photos to make one transition")
        choices = _index_choices(request.join_choices, photos)

        n_clips = len(photos) - 1
        connective = pick_connective_object(photos)
        durations = plan_durations(
            request.beat_grid,
            n_clips,
            request.caps,
            target_runtime_s=request.target_runtime_s,
        )
        resolution = _resolution_hint(
            request.caps, has_on_image_text=request.has_on_image_text
        )

        warnings = _capability_warnings(request.caps)
        if request.target_runtime_s is not None:
            drift = durations.total_runtime_s - request.target_runtime_s
            if abs(drift) >= 1.0:
                warnings.append(
                    f"target runtime {request.target_runtime_s:.0f}s unreachable with "
                    f"{n_clips} clips at {request.caps.duration_range[0]}-"
                    f"{request.caps.duration_range[1]}s: plan is "
                    f"{durations.total_runtime_s}s ({drift:+.0f}s)"
                )

        # -- pass 1: choose a device and build a spec per pair ------------- #
        tracker = VarietyTracker()
        drafts: list[
            tuple[int, Device | None, TransitionSpec, tuple[Violation, ...], bool]
        ] = []

        for ordinal in range(n_clips):
            from_facts, to_facts = photos[ordinal], photos[ordinal + 1]
            identity_change = is_identity_change(from_facts, to_facts)

            # Descriptors are copied verbatim out of vision output, and V6 now scans them. A
            # descriptor carrying a speech verb cannot be named — report it rather than
            # rewriting it, since a rewritten descriptor no longer describes anybody real.
            _, unnameable = partition_descriptors(from_facts, to_facts)
            for descriptor in unnameable:
                warnings.append(
                    f"clip {ordinal}: descriptor {descriptor!r} cannot be named (a speech verb "
                    "or sentence-length text from analysis); covered by the group clause instead"
                )

            candidates = eligible_devices(
                from_facts,
                to_facts,
                identity_change=identity_change,
                connective_object=connective,
            )
            choice = choices.get((from_facts.photo_id, to_facts.photo_id))
            device = tracker.choose(candidates)

            # A hard cut is legal for an identity change too: V8 exempts HARD_CUT, because a cut
            # has no in-between frames and so nothing to morph. That covered a route with three
            # consecutive identity changes — the reference film cut in exactly that situation,
            # twice — but not the case below, where the window has eaten the cut as well.
            forced = device is None and not tracker.allows(HARD_CUT_FAMILY)
            forced_reason = ""
            if choice is not None:
                # The user's choice wins outright — no eligibility filter, no variety check. Those
                # rules exist to protect a *proposal*; this is not one. Every objection they have
                # still gets computed and reported below, which is the split the policy reversal
                # settled: keep every detector, change only the verdict.
                device = DEVICES_BY_ID[choice.device_id] if choice.device_id else None
                forced = False
            elif forced:
                # No legal option left. The planner used to raise `PlanningInfeasible` here, which
                # is a dead end rather than an escalation: no route, no film, nothing to act on.
                # It proposes instead (AC-M2-19) — the safest device that FITS THE TWO PHOTOS,
                # variety set aside, or a cut if nothing fits — and records why the proposal is
                # not clean so Gate B can show it and the user can pick something else.
                #
                # Variety is the only rule allowed to be spent this way. It is the one V7 exists
                # to enforce as taste, and taste is the user's; every other rule is about the clip
                # being honest, and a dishonest clip is not a proposal worth making.
                device = candidates[0] if candidates else None
                forced_reason = (
                    f"no transition fits {from_facts.photo_id} → {to_facts.photo_id} without "
                    f"repeating a kind already used in the last {VARIETY_WINDOW} clips "
                    f"({tracker.blocked_reason(HARD_CUT_FAMILY)})"
                )

            is_hard_cut = device is None
            family = device.family if device is not None else HARD_CUT_FAMILY

            source_object = (
                source_object_for(device, from_facts, to_facts) if device else ""
            )
            occluder = device.build_occluder(source_object) if device else None
            duration_s = durations.durations_s[ordinal]

            spec = TransitionSpec(
                from_photo=from_facts.photo_id,
                to_photo=to_facts.photo_id,
                role=_role(
                    ordinal, n_clips, is_hard_cut=is_hard_cut, end_card=request.end_card
                ),
                duration_s=duration_s,
                device_family=family,
                occluder=occluder,
                camera=list(_camera_moves(device)),
                people_actions=list(
                    build_people_actions(from_facts, to_facts, rotation_offset=ordinal)
                ),
                phases=list(build_phases(duration_s, has_occluder=occluder is not None)),
                props_entering=list(
                    _props_for(device, source_object) if device else ()
                ),
                # WHICH ambience is planning intent and reviewable at Gate B; the wording is
                # S5's. `soundscape` stays empty -- S5 owns every word, and an empty free-text
                # field is that boundary holding.
                soundscape_kind=resolve_ambience(from_facts.setting, to_facts.setting),
                soundscape="",
                constraints=_constraints(request.policy),
                effect_budget_s=1.0,  # V9's ceiling: people are the subject
            )

            ctx = PlanContext(
                from_facts=from_facts, to_facts=to_facts, film=tracker.film_context()
            )
            violations = validate_static(spec, ctx)
            advisories: tuple[Violation, ...] = ()
            if violations and choice is not None:
                # The user picked this. Nothing is a bug and nothing raises — every rule is
                # overridable and the choice is theirs (`AC-M2-18`). What the planner owes them is
                # the full list of objections, with each one's evidence, so the screen can show it.
                if choice.acknowledged:
                    # Record it as the USER's override, in the field built for exactly that, then
                    # re-validate so the returned violations come back marked `overridden`. This
                    # is not the planner self-overriding: it is carrying a human's decision, which
                    # is what `overrides` has always been for.
                    spec = spec.model_copy(
                        update={
                            "overrides": {v.rule_id: ACKNOWLEDGED for v in violations}
                            | dict(spec.overrides)
                        }
                    )
                    violations = validate_static(spec, ctx)
                advisories = tuple(violations)
                warnings.append(
                    f"clip {ordinal}: your chosen transition "
                    f"({choice.device_id or 'hard cut'}) breaks "
                    + ", ".join(v.rule_id for v in violations)
                    + ("; kept, acknowledged" if choice.acknowledged else "; not yet acknowledged")
                )
            elif violations:
                # `forced` says the planner knowingly spent variety because nothing legal was
                # left, so V7 becomes an advisory the user resolves at Gate B. Everything else
                # still raises: those rules are about the clip being honest, and a planner that
                # downgraded them would be inventing permission it was not given.
                spent, real = _split_forced_violations(violations, forced=forced)
                if real:
                    raise PlanningError(ordinal, real)
                advisories = spent
                warnings.append(f"clip {ordinal}: {forced_reason}")

            tracker.record(family)
            drafts.append((ordinal, device, spec, advisories, choice is not None))

        # -- pass 2: segment the route ------------------------------------ #
        segments = place_boundaries(
            n_clips,
            hard_cut_clips=[o for o, d, _, _, _ in drafts if d is None],
            section_start_clips=section_boundary_clips(request.beat_grid, durations),
            max_clips_per_segment=request.max_clips_per_segment,
        )

        clips = tuple(
            PlannedClip(
                ordinal=ordinal,
                segment_ordinal=segment_of_clip(segments, ordinal).ordinal,
                device_id=device.device_id if device else None,
                spec=spec,
                start_s=durations.starts_s[ordinal],
                chains_from_previous=(
                    segment_of_clip(segments, ordinal).first_clip != ordinal
                ),
                resolution_hint=resolution,
                qc_notes=_qc_notes(device),
                advisories=advisories,
                chosen_by_user=chosen,
            )
            for ordinal, device, spec, advisories, chosen in drafts
        )

        return FilmPlan(
            photo_order=tuple(p.photo_id for p in photos),
            connective_object=connective,
            clips=clips,
            segments=segments,
            duration_plan=durations,
            warnings=tuple(warnings),
        )


def validate_plan(plan: FilmPlan, photos: Sequence[PhotoFacts]) -> dict[int, list[Violation]]:
    """Re-run every STATIC rule over a finished plan, independently of how it was built.

    This is what Gate B runs. It rebuilds the `FilmContext` from the plan itself rather than
    trusting the planner's bookkeeping, so a variety bug cannot hide behind the same counter
    that produced it.
    """
    by_id = {p.photo_id: p for p in photos}
    tracker = VarietyTracker()
    out: dict[int, list[Violation]] = {}

    for clip in plan.clips:
        ctx = PlanContext(
            from_facts=by_id[clip.spec.from_photo],
            to_facts=by_id[clip.spec.to_photo],
            film=tracker.film_context(),
        )
        violations = validate_static(clip.spec, ctx)
        if violations:
            out[clip.ordinal] = violations
        tracker.record(DeviceFamily(clip.spec.device_family))

    return out


def unchained_boundaries(plan: FilmPlan) -> tuple[int, ...]:
    """Clip ordinals that start a segment — the ones S6 may submit immediately.

    Every other clip waits on its predecessor's extracted last frame, because
    `first_frame` is the only anchor the model honours (~3.5 against `last_frame`'s ~12.3).
    """
    return tuple(c.ordinal for c in plan.clips if not c.chains_from_previous)
