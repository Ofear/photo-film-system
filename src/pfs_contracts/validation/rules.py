"""V1-V11: the reference project's failures as machine-checked invariants.

RULE IDS ARE STABLE. docs/04 (repair ladder) and docs/10 (acceptance criteria) reference
them by ID. Never renumber; append only.

THE TWO-PHASE SPLIT IS THE IMPORTANT PART.
  * V1-V9  are STATIC   — checkable at Gate B from the plan alone, before any spend.
  * V10-V11 are DEFERRED — they need the RESOLVED first frame, which for every clip after
    the first does not exist until the previous clip has been generated (chaining).

So Gate B validates and quotes on V1-V9 only; its approval cannot promise V10/V11
compliance. Those run in the generation worker immediately before submit() — still
pre-spend, so a violation costs nothing, but it can fail *after* the user approved the
plan, which is why V10 auto-repairs rather than escalating.
"""

from __future__ import annotations

import re
from collections.abc import Callable
from dataclasses import dataclass
from dataclasses import field as dc_field

from ..domain.enums import (
    BANNED_DEVICE_FAMILIES,
    BANNED_OCCLUDERS,
    IDENTITY_SAFE_FAMILIES,
    ClipRole,
    CoverageMode,
    EntryMode,
    Severity,
    ValidationPhase,
)
from ..domain.spec import TransitionSpec
from ..domain.values import FilmContext, PhotoFacts, ResolvedFrameFacts, Violation
from .banned_verbs import find_banned_verb

# --------------------------------------------------------------------------- #
# Tunables. Values come from measurement, not taste — see the `evidence` field
# of each rule for the clip that produced them.
# --------------------------------------------------------------------------- #

MAX_UNJUSTIFIED_DURATION_S = 5  # 14 (6.6s) was 41% frozen; 14b at the same length was 0%
MIN_PHASES_FOR_LONGER = 3
VARIETY_WINDOW = 3  # families may not repeat within this many clips
MAX_FAMILY_SHARE = 0.35  # nor exceed this share of the whole film
MAX_EFFECT_BUDGET_S = 1.0  # people are the subject, effects are not

#: Beyond this many individually named people, prompt adherence degrades and the extra
#: names buy nothing — every reference prompt for a crowded photo named a few people and
#: then covered the remainder with one group clause ("everyone stays in motion — ...").
#: So V4 requires named actions up to this count PLUS a group clause when more are visible;
#: it does not require one named action per head.
MAX_NAMED_ACTIONS = 3

#: V12 word caps on the strings the PLANNER emits. Measured, not guessed: the planner's longest
#: legitimate action is 3 words ("turning to look") and its longest descriptor is 5 ("man in grey
#: basketball t-shirt"), while S5's rendered form of the same group clause is 10 ("stays in motion
#: — shoulders shifting, one adjusting his hair"). The caps sit above what planning emits and
#: below a sentence, which is the only symptom available for "S4 started writing prose".
MAX_ACTION_WORDS = 5
MAX_DESCRIPTOR_WORDS = 8

#: Ignored when matching a prop description against what a frame actually contains.
_MATCH_STOPWORDS = frozenset(
    {"a", "an", "the", "of", "with", "and", "in", "on", "his", "her", "their", "some"}
)


@dataclass(frozen=True)
class PlanContext:
    """Everything a STATIC rule may look at."""

    from_facts: PhotoFacts
    to_facts: PhotoFacts
    film: FilmContext = dc_field(default_factory=FilmContext)


@dataclass(frozen=True)
class Rule:
    rule_id: str
    phase: ValidationPhase
    severity: Severity
    overridable: bool
    prevents: str
    evidence: str
    description: str


#: EVERY rule may be overridden by a HUMAN at Gate B with a recorded justification.
#:
#: This used to be {"V5", "V7", "V9", "V12"}, with the other eight described as invariants. That
#: was wrong, and the reason is worth keeping written down: **we are not the model.** The provider
#: enforces its own terms, so a second gate on top can only ever block something the model was
#: willing to generate — pure downside for the user. These twelve rules encode what went wrong
#: while making ONE film; they are craft advice, not law. A user who wants a cross-dissolve should
#: get a cross-dissolve.
#:
#: So V1-V12 are now advisory: they are measured, reported at Gate B with the evidence, and a human
#: decides. Nothing here refuses a request. What survives is the part that was always valuable —
#: telling you that a join will read as a PowerPoint fade *before* you spend money on it.
OVERRIDABLE = frozenset(
    {"V1", "V2", "V3", "V4", "V5", "V6", "V7", "V8", "V9", "V10", "V11", "V12"}
)


RULES: dict[str, Rule] = {
    "V1": Rule("V1", ValidationPhase.STATIC, Severity.BLOCKING, True,
               "dissolve", "confetti (clip 12), light bloom (clip 16)",
               "no PARTICLE/LIGHT occluder kind and no PARTICLE/EFFECT device family"),
    "V2": Rule("V2", ValidationPhase.STATIC, Severity.BLOCKING, True,
               "dissolve", "clip 13",
               "an occluder is required when the two photos differ in setting"),
    "V3": Rule("V3", ValidationPhase.STATIC, Severity.BLOCKING, True,
               "dissolve", "clips 12, 13, 16, 22",
               "the occluder must cover the FULL frame"),
    "V4": Rule("V4", ValidationPhase.STATIC, Severity.DEGRADING, True,
               "freeze", "clips 13, 14",
               "up to 3 visible people need a named continuing action; beyond 3, one "
               "action must cover the group so nobody is left with nothing to hold"),
    "V5": Rule("V5", ValidationPhase.STATIC, Severity.DEGRADING, True,
               "freeze (idle time)", "14 (41% frozen) vs 14b (0%)",
               "duration over 5s must be justified by >=3 phases that fill it"),
    "V6": Rule("V6", ValidationPhase.STATIC, Severity.BLOCKING, True,
               "fabricated speech", "clips 14b, 14c",
               "no action may describe speech"),
    "V7": Rule("V7", ValidationPhase.STATIC, Severity.DEGRADING, True,
               "repetition", "'you used the same in wall transition already'",
               "device family must not repeat within 3 clips nor exceed 35% of the film"),
    "V8": Rule("V8", ValidationPhase.STATIC, Severity.BLOCKING, True,
               "erased faces", "clip 11 (0.8s headless)",
               "an identity change must be occluded or travelled, never morphed in view"),
    "V9": Rule("V9", ValidationPhase.STATIC, Severity.DEGRADING, True,
               "effect over people", "clip 14b",
               "effect budget must not exceed 1.0s"),
    "V10": Rule("V10", ValidationPhase.DEFERRED, Severity.BLOCKING, True,
                "missing prop", "clip 19, failed twice",
                "a prop absent from the resolved first frame must enter FROM_FRAME_EDGE"),
    "V12": Rule("V12", ValidationPhase.STATIC, Severity.DEGRADING, True,
                "prose leaking out of planning", "docs/08 §7 item 2",
                "planner-emitted strings must be short: <=5 words for an action, <=8 for a "
                "descriptor or occluder object. S4 emits structure; S5 emits prose"),
    "V11": Rule("V11", ValidationPhase.DEFERRED, Severity.DEGRADING, True,
                "invented details", "19b's phantom wooden plaque",
                "the opening must be described from the resolved frame, not the source photo"),
}


# --------------------------------------------------------------------------- #
# STATIC rules (V1-V9) — run at Gate B, before any spend
# --------------------------------------------------------------------------- #

def _v1(spec: TransitionSpec, ctx: PlanContext) -> str | None:
    if spec.role is ClipRole.HARD_CUT:
        return None
    # The family is checked even when no occluder is declared: a PARTICLE or EFFECT device
    # dissolves whether or not something else was named alongside it.
    if spec.device_family in BANNED_DEVICE_FAMILIES:
        return (
            f"device family {spec.device_family.value!r} is never selectable — it dissolves "
            "rather than occludes (confetti in clip 12, light bloom in clip 16)"
        )
    if spec.occluder is None:
        return None
    if spec.occluder.kind in BANNED_OCCLUDERS:
        return (
            f"occluder kind {spec.occluder.kind.value!r} cannot hide a scene change — "
            "particles leave gaps and light is not matter, so both scenes stay visible"
        )
    return None


def _v2(spec: TransitionSpec, ctx: PlanContext) -> str | None:
    if spec.role is ClipRole.HARD_CUT:
        return None
    if ctx.from_facts.setting != ctx.to_facts.setting and spec.occluder is None:
        return (
            f"setting changes ({ctx.from_facts.setting!r} -> {ctx.to_facts.setting!r}) "
            "with no occluder; the model will cross-dissolve"
        )
    return None


def _v3(spec: TransitionSpec, ctx: PlanContext) -> str | None:
    if spec.role is ClipRole.HARD_CUT or spec.occluder is None:
        return None
    if spec.occluder.coverage is not CoverageMode.FULL_FRAME:
        return "occluder coverage is PARTIAL; a scene change needs FULL_FRAME coverage"
    return None


def _v4(spec: TransitionSpec, ctx: PlanContext) -> str | None:
    # Count DISTINCT people by descriptor. Summing both photos double-counts anyone who
    # appears in each — which is the common case for a transition inside one location.
    descriptors = {p.descriptor for p in ctx.from_facts.visible_people} | {
        p.descriptor for p in ctx.to_facts.visible_people
    }
    visible = len(descriptors)
    if visible == 0:
        return None

    named = [a for a in spec.people_actions if not a.covers_group]
    group = [a for a in spec.people_actions if a.covers_group]

    if not spec.people_actions:
        return f"{visible} visible people but no named actions; the landing will freeze"

    required_named = min(visible, MAX_NAMED_ACTIONS)
    if len(named) < required_named:
        return (
            f"{visible} visible people but only {len(named)} individually named actions; "
            f"name at least {required_named}, each continuing to the final frame"
        )
    if visible > MAX_NAMED_ACTIONS and not group:
        return (
            f"{visible} visible people with {len(named)} named actions and no group clause; "
            f"the {visible - len(named)} unnamed people have nothing to hold and will freeze"
        )
    return None


def _v5(spec: TransitionSpec, ctx: PlanContext) -> str | None:
    if spec.duration_s <= MAX_UNJUSTIFIED_DURATION_S:
        return None
    if len(spec.phases) < MIN_PHASES_FOR_LONGER:
        return (
            f"duration {spec.duration_s}s exceeds {MAX_UNJUSTIFIED_DURATION_S}s with only "
            f"{len(spec.phases)} phases; the model will finish early and sit on the end frame"
        )
    if spec.total_phase_seconds < spec.duration_s:
        return (
            f"phases account for {spec.total_phase_seconds:.1f}s of a {spec.duration_s}s clip; "
            "the remainder is idle time and will freeze"
        )
    return None


def _v6(spec: TransitionSpec, ctx: PlanContext) -> str | None:
    # Scan EVERY field that reaches the model as prose, not just `action`. `who` and
    # `occluder.source_object` are copied verbatim out of PhotoFacts -- i.e. out of a vision
    # model's word choice rather than any section's closed vocabulary -- so
    #     PersonAction(who="woman answering the phone", action="nodding")
    # satisfied the old rule while the compiled prompt still read "woman answering the phone
    # nodding". CCR-M-02 was this failure in a human-written prompt; this one needs no author
    # at all, because the VLM volunteers the verb. Filed by S3,
    # docs/ccr/analysis-v6-scope-excludes-copied-text.md.
    #
    # Strict scanning (no negation exemption): these are FRAGMENTS, not finished prompts.
    for action in spec.people_actions:
        for label, text in (("action", action.action), ("descriptor", action.who)):
            hit = find_banned_verb(text)
            if hit:
                return (
                    f"{label} for {action.who!r} contains {hit!r} — putting invented words in "
                    "a real colleague's mouth is fabrication. Motivate with an eyeline instead"
                )
    if spec.occluder is not None:
        hit = find_banned_verb(spec.occluder.source_object)
        if hit:
            return (
                f"occluder source_object {spec.occluder.source_object!r} contains {hit!r}; it is "
                "formatted straight into the prompt, so the fabrication reaches the model even "
                "though no action mentions speech"
            )
    return None


def _v7(spec: TransitionSpec, ctx: PlanContext) -> str | None:
    fam = spec.device_family.value
    window = ctx.film.recent_families[-VARIETY_WINDOW:]
    if fam in window:
        return (
            f"device family {fam!r} was used within the last {VARIETY_WINDOW} clips "
            f"(recent: {list(window)}); vary the family, not just the prop"
        )
    if ctx.film.total_clips >= 5:
        share = (ctx.film.family_counts.get(fam, 0) + 1) / (ctx.film.total_clips + 1)
        if share > MAX_FAMILY_SHARE:
            return (
                f"device family {fam!r} would reach {share:.0%} of the film, over the "
                f"{MAX_FAMILY_SHARE:.0%} cap"
            )
    return None


def _v8(spec: TransitionSpec, ctx: PlanContext) -> str | None:
    # A hard cut has no in-between frames, so there is nothing to morph and no head to erase.
    # V8's evidence is clip 11's IN-VIEW morph specifically. Without this exemption a route
    # with three consecutive identity changes is unplannable: the second consumes
    # OBJECT_OCCLUSION, V7's window blocks it for three clips, and the third has no legal
    # family left — so the planner escalated to a human where the reference film simply cut
    # (it did exactly that twice, including the cut-to-black at 0:36). Filed as
    # docs/ccr/planning-v8-has-no-hard-cut-exemption.md.
    if spec.role is ClipRole.HARD_CUT:
        return None
    a = {p.descriptor for p in ctx.from_facts.visible_people}
    b = {p.descriptor for p in ctx.to_facts.visible_people}
    if not a or not b or a & b:
        return None  # same or overlapping people, or nobody visible: no identity change
    if spec.device_family not in IDENTITY_SAFE_FAMILIES:
        return (
            f"the two photos hold different people and family {spec.device_family.value!r} "
            "morphs them in view; that erased every head for 0.8s in clip 11. Use "
            "CONTINUOUS_TRAVEL or hide the swap behind an occluder"
        )
    return None


def _v9(spec: TransitionSpec, ctx: PlanContext) -> str | None:
    if spec.effect_budget_s > MAX_EFFECT_BUDGET_S:
        return (
            f"effect budget {spec.effect_budget_s}s exceeds {MAX_EFFECT_BUDGET_S}s; "
            "people are the subject, effects are not"
        )
    return None


def _v12(spec: TransitionSpec, ctx: PlanContext) -> str | None:
    # docs/08 §7 predicted S4 and S5 would argue over who owns wording, and stated the line: S4
    # emits structure, S5 emits prose. Nothing in the schema distinguished
    # action="nodding" from action="he nods warmly at his colleague as the light shifts" -- both
    # validate, so a future planner change (or an LLM-assisted one) can start writing prose and
    # every other test still passes. A word count is crude, but "a sentence appeared where a token
    # belongs" is exactly what needs catching. Raised by S4.
    for action in spec.people_actions:
        if len(action.action.split()) > MAX_ACTION_WORDS:
            return (
                f"action {action.action!r} is {len(action.action.split())} words, over the "
                f"{MAX_ACTION_WORDS}-word cap; emit a token and let the compiler phrase it"
            )
        if len(action.who.split()) > MAX_DESCRIPTOR_WORDS:
            return (
                f"descriptor {action.who!r} is {len(action.who.split())} words, over the "
                f"{MAX_DESCRIPTOR_WORDS}-word cap; it is copied verbatim into the prompt"
            )
    if spec.occluder is not None:
        obj = spec.occluder.source_object
        if len(obj.split()) > MAX_DESCRIPTOR_WORDS:
            return (
                f"occluder source_object {obj!r} is {len(obj.split())} words, over the "
                f"{MAX_DESCRIPTOR_WORDS}-word cap; name the object, do not describe the shot"
            )
    return None


STATIC_CHECKS: dict[str, Callable[[TransitionSpec, PlanContext], str | None]] = {
    "V1": _v1, "V2": _v2, "V3": _v3, "V4": _v4, "V5": _v5,
    "V6": _v6, "V7": _v7, "V8": _v8, "V9": _v9, "V12": _v12,
}


# --------------------------------------------------------------------------- #
# DEFERRED rules (V10-V11) — run immediately before submit(), still pre-spend
# --------------------------------------------------------------------------- #

def _tokens(text: str) -> frozenset[str]:
    """Significant lowercase word tokens. Word-level, never character-level."""
    words = re.findall(r"[a-z0-9]+", text.lower())
    return frozenset(w for w in words if w not in _MATCH_STOPWORDS)


def _present_in(description: str, visible: list[str]) -> bool:
    """Is `description` one of the objects the frame actually contains?

    Token containment in either direction: "carton" matches "cardboard milk carton", and
    "white visitor coat" matches "coat". Character-level substring matching, which this
    replaces, also matched "hand" against "handbag" and "cow" against "cowboy hat" — a
    false PASS on exactly the rule that cost clip 19 two generations.
    """
    want = _tokens(description)
    if not want:
        return False
    return any(
        (have := _tokens(obj)) and (want <= have or have <= want)
        for obj in visible
    )


def _v10(spec: TransitionSpec, frame: ResolvedFrameFacts) -> str | None:
    visible = list(frame.objects_visible)
    for prop in spec.props_entering:
        if prop.entry is EntryMode.FROM_FRAME_EDGE:
            continue
        if not _present_in(prop.description, visible):
            return (
                f"prop {prop.description!r} is not visible in the resolved first frame but is "
                f"described as {prop.entry.value!r}; the model will substitute whatever object "
                "really is there. Bring it in from the frame edge instead"
            )
    return None


def _v11(spec: TransitionSpec, frame: ResolvedFrameFacts) -> str | None:
    if frame.source != "resolved_frame":
        return (
            f"opening described from {frame.source!r} rather than the resolved frame; "
            "the model invents details that were never in the original"
        )
    visible = list(frame.objects_visible)
    for claim in spec.opening_claims:
        if not _present_in(claim, visible):
            return (
                f"opening claims {claim!r}, which is not in the resolved first frame; "
                "describe only what is actually there"
            )
    return None


DEFERRED_CHECKS: dict[str, Callable[[TransitionSpec, ResolvedFrameFacts], str | None]] = {
    "V10": _v10, "V11": _v11,
}


# --------------------------------------------------------------------------- #
# Entry points
# --------------------------------------------------------------------------- #

def _repair_hint(rule_id: str) -> str:
    """What the repair ladder should try. Mirrors docs/04 §4."""
    return {
        "V1": "swap occluder to a solid FULL_FRAME family; prefer MOTION_BLUR",
        "V2": "add an occluder motivated by something in the two photos",
        "V3": "state that the occluder completely fills the frame while still moving",
        "V4": "add a named continuing action for every visible person",
        "V5": "reduce duration to 5s, or add phases that fill the runtime",
        "V6": "replace the speech verb with an eyeline, laugh, nod or gesture",
        "V7": "choose a different device family",
        "V8": "use CONTINUOUS_TRAVEL (walk-through) or occlude the swap",
        "V9": "cut the effect to <=1.0s and spend the rest on faces",
        "V10": (
            "set entry=FROM_FRAME_EDGE "
            "('a hand reaches in from the left edge of frame holding X')"
        ),
        "V11": "rewrite the opening from the resolved frame; drop unsupported claims",
        "V12": "emit a short token from the closed vocabulary; the compiler renders the sentence",
    }.get(rule_id, "")


def _violation(rule_id: str, message: str, spec: TransitionSpec) -> Violation:
    rule = RULES[rule_id]
    overridden = rule_id in OVERRIDABLE and rule_id in spec.overrides
    return Violation(
        rule_id=rule_id,
        severity=Severity.COSMETIC if overridden else rule.severity,
        message=message,
        suggested_repair=_repair_hint(rule_id),
        overridden=overridden,
    )


def validate_static(spec: TransitionSpec, ctx: PlanContext) -> list[Violation]:
    """V1-V9. Safe to run at Gate B: needs no generated artifact, costs nothing."""
    out: list[Violation] = []
    for rule_id, check in STATIC_CHECKS.items():
        msg = check(spec, ctx)
        if msg:
            out.append(_violation(rule_id, msg, spec))
    return out


def validate_deferred(spec: TransitionSpec, frame: ResolvedFrameFacts) -> list[Violation]:
    """V10-V11. Run immediately before submit(), once the resolved first frame exists."""
    out: list[Violation] = []
    for rule_id, check in DEFERRED_CHECKS.items():
        msg = check(spec, frame)
        if msg:
            out.append(_violation(rule_id, msg, spec))
    return out


def blocking(violations: list[Violation]) -> list[Violation]:
    return [v for v in violations if v.severity is Severity.BLOCKING]


def may_spend(violations: list[Violation]) -> bool:
    """The gate: no generation may be submitted while a BLOCKING violation stands."""
    return not blocking(violations)


def auto_repair_v10(spec: TransitionSpec) -> TransitionSpec:
    """Rewrite offending props as frame-edge entries.

    V10 fails *after* the user approved the plan, so blocking the film would be worse UX
    than this correction — and it is the fix that actually worked (clip 20's white coat
    entered from the frame edge; clip 19's asserted carton never appeared at all).

    Returns a new spec through `model_validate`, so the repair is re-validated rather than
    assigned in place. The original is left intact for the ledger.
    """
    data = spec.model_dump()
    for prop in data["props_entering"]:
        prop["entry"] = EntryMode.FROM_FRAME_EDGE
    return TransitionSpec.model_validate(data)
