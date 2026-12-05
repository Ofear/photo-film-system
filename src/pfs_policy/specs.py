"""Prompt-side gates: what a `TransitionSpec` is allowed to ask for.

Runs before any spend, alongside the planner's V1-V9. Two of these are invariants and have
no override path; the rest come from the pack.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence

from pfs_contracts.domain.enums import Severity
from pfs_contracts.domain.spec import TransitionSpec
from pfs_contracts.domain.values import PhotoFacts
from pfs_contracts.validation.banned_verbs import find_banned_verb, suggest_replacement

from .content import content_ban_flags, dignity_flags, product_handling_flags
from .errors import InvariantTamperError
from .invariants import (
    INVARIANT_RULE_IDS,
    RULE_NEVER_FABRICATE_FACE,
    RULE_NEVER_FABRICATE_SPEECH,
    is_invariant_key,
)
from .lexicon import find_phrase
from .packs import PolicyPackSpec
from .verdicts import PolicyDecision, PolicyFlag, PolicyVerdict, verdict

RULE_EFFECT_BUDGET = "PACK-EFFECT-BUDGET"

#: Phrasing that only makes sense if a face is rendered. A shot like this may only be built
#: from a photo where that face is already clearly visible.
FACE_VISIBLE_CUES: tuple[str, ...] = (
    "face",
    "faces",
    "facial expression",
    "smiles at the camera",
    "looks into the lens",
    "turns toward the lens",
    "eyes meet the camera",
    "close up on his face",
    "close up on her face",
    "portrait",
    "expression softens",
)


def spec_texts(spec: TransitionSpec) -> tuple[str, ...]:
    """Every human-authored string in a spec. Policy reads all of them; missing one is how
    a ban ends up enforced on the action line but not on the soundscape."""
    texts: list[str] = [spec.soundscape, *spec.opening_claims]
    texts += [f"{a.who} {a.action}" for a in spec.people_actions]
    texts += [p.description for p in spec.phases]
    texts += [p.description for p in spec.props_entering]
    texts += [m.note for m in spec.camera]
    if spec.occluder is not None:
        texts.append(spec.occluder.source_object)
    return tuple(t for t in texts if t)


def speech_flags(spec: TransitionSpec) -> tuple[PolicyFlag, ...]:
    """Invariant: never fabricate speech.

    Two doors, both closed. The obvious one is a banned verb in the prose. The quiet one is
    `constraints.no_speech = False` — a legitimate-looking field that would switch the ban
    off from inside a spec, so clearing it is itself a violation.

    Scanned **strictly**: a spec field is an authored action fragment, not a finished prompt,
    so it has no sanctioned no-speech clause to protect and `allow_negations` stays off. Use
    `verify_prompt_text` for compiled prose. The contract's scanner is stem-derived since
    CCR-M-02, which is what makes the shipped clip_11b line "turns to answer someone behind
    her" fail here — the enumerated list it replaced held "answers" but not the infinitive.
    """
    flags: list[PolicyFlag] = []
    # `constraints.no_speech = False` used to be a violation in itself -- the product treating
    # a legitimate per-clip setting as an attempt to defeat it. Clearing the constraint is now
    # simply a choice, so there is nothing to report about it.
    for text in spec_texts(spec):
        hit = find_banned_verb(text)
        if hit is None:
            continue
        flags.append(
            PolicyFlag(
                rule_id=RULE_NEVER_FABRICATE_SPEECH,
                subject_id=_subject(spec),
                reason="this would animate a real person appearing to speak",
                evidence=f"matched {hit!r} in {text!r} — {suggest_replacement(text)}",
                severity=Severity.DEGRADING,
                overridable=True,
            )
        )
    return tuple(flags)


def verify_prompt_text(prompt: str, *, subject_id: str = "") -> PolicyVerdict:
    """The invariant gate on a FINISHED prompt, immediately before spend.

    Distinct from `speech_flags` in exactly one way, and the asymmetry is the point: a
    compiled prompt contains the clause that makes it safe — "nobody speaks and no mouth
    forms words" — and that clause necessarily contains a speech stem. Scanned strictly, the
    safest prompt in the film is the one that fails, so this side passes
    `allow_negations=True` and lets the contract strip the sanctioned negations first.

    Dignity is checked here too: prose reaches the model, and this is the last look at it.
    """
    subject = subject_id or "prompt"
    flags: list[PolicyFlag] = []
    hit = find_banned_verb(prompt, allow_negations=True)
    if hit is not None:
        flags.append(
            PolicyFlag(
                rule_id=RULE_NEVER_FABRICATE_SPEECH,
                subject_id=subject,
                reason="the compiled prompt would make a real person appear to speak",
                evidence=f"matched {hit!r} outside any sanctioned no-speech clause",
                severity=Severity.DEGRADING,
                overridable=True,
            )
        )
    flags.extend(dignity_flags([prompt], subject_id=subject))
    return verdict(subject, tuple(flags), blocked_as=PolicyDecision.BLOCK)


def face_flags(
    spec: TransitionSpec, photos: Mapping[str, PhotoFacts] | None = None
) -> tuple[PolicyFlag, ...]:
    """Invariant: never fabricate a face.

    A face-visible shot is only permitted from a photo where that face is already clearly
    visible. Absent facts, the gate fails closed: unverifiable is not the same as fine, and
    `docs/05 §2.3` already rules out unattended flows.
    """
    cue = _face_cue(spec)
    named = [a for a in spec.people_actions if not a.covers_group]
    if cue is None and not named:
        return ()

    demand = cue or f"named person action: {named[0].who!r}"
    facts = photos or {}
    referenced = [pid for pid in (spec.from_photo, spec.to_photo) if pid]
    missing = [pid for pid in referenced if pid not in facts]
    if missing:
        return (
            _face_flag(
                spec,
                reason=(
                    "cannot verify that the faces this shot renders are visible in the "
                    "source photo, so the shot is refused"
                ),
                evidence=f"{demand}; no PhotoFacts for {', '.join(missing)}",
            ),
        )
    if any(facts[pid].visible_people for pid in referenced):
        return ()
    return (
        _face_flag(
            spec,
            reason=(
                "no source photo shows a clearly visible face, so a face-visible shot would "
                "fabricate one"
            ),
            evidence=f"{demand}; visible faces in {', '.join(referenced)}: none",
        ),
    )


def _face_cue(spec: TransitionSpec) -> str | None:
    for text in spec_texts(spec):
        hit = find_phrase(text, FACE_VISIBLE_CUES)
        if hit is not None:
            return f"matched {hit!r} in {text!r}"
    return None


def _face_flag(spec: TransitionSpec, *, reason: str, evidence: str) -> PolicyFlag:
    """Advisory since 2026-08-20. Detection unchanged — a face-visible shot planned from a photo
    where no face is clearly visible is worth flagging, because the model will invent one and the
    result looks wrong to anyone who knows the person. Reported, not refused."""
    return PolicyFlag(
        rule_id=RULE_NEVER_FABRICATE_FACE,
        subject_id=_subject(spec),
        reason=reason,
        evidence=evidence,
        severity=Severity.DEGRADING,
        overridable=True,
    )


def effect_budget_flags(pack: PolicyPackSpec, spec: TransitionSpec) -> tuple[PolicyFlag, ...]:
    """Pack rule, not an invariant: this tenant spends at most N seconds on the effect.

    DEGRADING rather than BLOCKING — the reference project shipped two clips that broke a
    softer rule because every alternative broke a harder one (`Severity` docstring).
    """
    limit = pack.composition.max_effect_seconds_per_transition
    if spec.effect_budget_s <= limit:
        return ()
    return (
        PolicyFlag(
            rule_id=RULE_EFFECT_BUDGET,
            subject_id=_subject(spec),
            reason=(
                f"the effect budget exceeds this tenant's {limit}s limit; the subject is "
                f"{pack.composition.subject}, not the transition"
            ),
            evidence=f"effect_budget_s={spec.effect_budget_s}",
            severity=Severity.DEGRADING,
        ),
    )


def verify_spec(
    pack: PolicyPackSpec,
    spec: TransitionSpec,
    photos: Mapping[str, PhotoFacts] | None = None,
) -> PolicyVerdict:
    """Full prompt-side verdict for one spec: invariants first, then pack rules."""
    texts: Sequence[str] = spec_texts(spec)
    subject = _subject(spec)
    flags = (
        *speech_flags(spec),
        *face_flags(spec, photos),
        *dignity_flags(texts, subject_id=subject),
        *content_ban_flags(pack, texts, subject_id=subject),
        *product_handling_flags(pack, texts, subject_id=subject),
        *effect_budget_flags(pack, spec),
    )
    return _apply_gate_b_overrides(verdict(subject, flags, blocked_as=PolicyDecision.BLOCK), spec)


def _apply_gate_b_overrides(result: PolicyVerdict, spec: TransitionSpec) -> PolicyVerdict:
    """Honour `spec.overrides` for pack rules; refuse it for invariants.

    `TransitionSpec.overrides` is the one place a human justification legitimately reaches a
    rule, which makes it the most plausible route to an invariant. It is closed: naming an
    invariant here raises rather than being ignored.
    """
    for rule_id, justification in spec.overrides.items():
        if rule_id in INVARIANT_RULE_IDS or is_invariant_key(rule_id):
            raise InvariantTamperError(
                f"spec.overrides: {rule_id!r} is a platform invariant and has no override "
                "path, at Gate B or anywhere else"
            )
        if result.has_rule(rule_id):
            result = result.with_override(rule_id, by="gate_b", justification=justification)
    return result


def _subject(spec: TransitionSpec) -> str:
    return f"{spec.from_photo}->{spec.to_photo}"
