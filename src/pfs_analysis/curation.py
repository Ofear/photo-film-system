"""Gate A's content: what the film is built from, what was flagged, and in the user's words why.

Curation is still the highest-risk automated step in the system (`docs/05 §2`) — a "pick the
best photos" ranker would happily place Memorial Day between two party shots, set to
*Unstoppable*. What changed on 2026-08-20 is **who decides**.

**Surface, don't decide** (`docs/05 §2.1`, revised). This module used to run two unconditional
exclusion layers of its own. It now runs *detectors* and one *configured* gate:

  1. **Policy verdicts** from a `pfs_contracts.protocols.PolicyEngine`, screening the
     `PhotoFacts` this section produces. Owned by S11; consumed, never re-decided. A blocking,
     un-overridden verdict excludes — because the tenant's own `PolicyPack` asked for it.
  2. **The tone gate**, which is now **off unless the active `PolicyPack` asks for it.**
     `EXCLUDING_TONES` (somber, ceremonial, clinical) is a named set for presets to reference,
     not platform law: `CELEBRATION_FILM` opts into it, and a documentary or a memorial film
     wants the opposite. Build the config with `CurationConfig.for_pack(pack)`.
  3. **The unclassified-tone flag**, which is **reported and never decides.** `tone is None`
     means our vision model was unsure. Excluding a user's own photo on that basis is the
     product overruling its user on a guess; the previous "unclassified MUST exclude" rule was
     the wrong spec. The flag stays, because "we could not classify this photo's tone" is
     genuinely useful at Gate A — it just does not act.

Every detector is kept. The reference folder really did hold Memorial Day photos, an IDF unit
visit and CPR drills mixed in with party shots, and surfacing that is the valuable half. It was
deciding *for* the user that was wrong.

Ranking lives in `ranking.py` and selection in `selection.py`; both consume `allowed`.
Selection still ranks and picks — a 2:47 film out of 148 photos is only possible because it
does — but **"not selected" is never "not allowed"**: `CurationConfig.always_include` lets a
photo the user explicitly wants stay selectable whatever the tone classifier thought.
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum

from pydantic import ConfigDict

from pfs_contracts.domain.enums import EXCLUDING_TONES, Severity, Tone
from pfs_contracts.domain.policy import PolicyPack
from pfs_contracts.domain.values import Frozen, PolicyFlag
from pfs_contracts.protocols import PolicyEngine

from .policy_port import flag_excludes
from .schema import PhotoAnalysis


class ExclusionCode(StrEnum):
    """Which layer produced a note. Distinct from the rule id: the code says where it came
    from, which is what makes both a false negative and a wrongly dropped photo debuggable
    after the fact.

    `UNCLASSIFIED_TONE` is a *reported* code, not a deciding one — see `CurationNote.excludes`.
    """

    POLICY = "policy"  # layer 1 — a PolicyEngine verdict
    TONE = "tone"  # layer 2 — a tone the active pack asked to exclude
    UNCLASSIFIED_TONE = "unclassified_tone"  # reported: the analyzer was unsure
    UNUSABLE = "unusable"  # below the hard quality floor: not a judgement call


class CurationNote(Frozen):
    """One explained observation about one photo. Prose, because Gate A shows it to a human
    (`docs/05 §2.4`).

    `excludes` is the field that carries the 2026-08-20 reversal: a note can be *recorded and
    shown* without keeping the photo out. Renamed from `ExclusionNote`, which was the wrong
    name once a note stopped implying an exclusion.
    """

    code: ExclusionCode
    rule_id: str
    explanation: str
    severity: Severity = Severity.BLOCKING
    overridable: bool = False

    #: Does this note keep the photo out of the film? `False` means "reported at Gate A, the
    #: photo is still in" — the unclassified-tone flag's whole purpose.
    excludes: bool = True


class CurationConfig(Frozen):
    """Film-intent configuration. **Everything that excludes is opt-in.**

    A bare `CurationConfig()` excludes nothing on tone: it reports what the classifier saw and
    lets the photo through. That is the reversal of the old default, where `allowed_tones`
    defaulted to `{CELEBRATORY, NEUTRAL}` and a validator refused to widen it — one film's
    editorial judgement enforced as platform law.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    #: Tones that exclude a photo *in this film*. Empty by default. A celebration film sets it
    #: to `EXCLUDING_TONES` (via `for_pack(CELEBRATION_FILM)`); a memorial film could set the
    #: opposite; most films set nothing and get the tone as information only.
    #:
    #: A denylist rather than the old allowlist, because that is the shape that has a
    #: permissive empty value — an empty allowlist would have excluded the entire corpus.
    excluding_tones: frozenset[Tone] = frozenset()

    #: A hard floor for a frame that cannot be used at all (motion-blurred, near-black).
    #: NOT a quality bar — quality below this is unusable, quality above it is *ranking*
    #: (`ranking.py`). A bar here would quietly turn curation into a beauty contest and
    #: shrink the set below the runtime target. Overridable, like every other note.
    min_quality_score: float = 0.15

    #: People are the subject (`docs/05 §1`, `composition.subject`). A photo with nobody in
    #: it is not excluded, only ranked below one with faces — an empty production hall is a
    #: legitimate establishing shot.
    require_people: bool = False

    #: Photos the user explicitly wants in the film. Curation's *own* layers (tone, quality
    #: floor, `require_people`) still report on them and stop deciding. This is the
    #: "not selected ≠ not allowed" boundary made mechanical: a user who says "keep image61"
    #: must not have it dropped because a classifier was unsure.
    #:
    #: Policy verdicts are deliberately NOT waived here — curation never re-decides a verdict
    #: the engine returned. A policy flag is overridden at Gate A, on the flag, by recording
    #: `PolicyFlag.overridden_by`, which is what keeps the override auditable.
    always_include: frozenset[str] = frozenset()

    @classmethod
    def for_pack(cls, pack: PolicyPack, **overrides: object) -> CurationConfig:
        """The config a tenant's pack asks for.

        `warm_tone_only` is the pack's request for a tone gate — it is what `CELEBRATION_FILM`
        sets and what `PolicyPack()` leaves off. Reading the request from the pack rather than
        hard-coding it here is the whole point: the same code builds a celebration film and a
        memorial film.
        """
        tones = EXCLUDING_TONES if pack.warm_tone_only else frozenset()
        return cls(excluding_tones=tones, **overrides)  # type: ignore[arg-type]


class PhotoVerdict(Frozen):
    """One photo's curation outcome: whether it is in, plus everything observed about it."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    asset_id: str
    excluded: bool
    #: Every note, deciding or not. Gate A renders all of them.
    notes: tuple[CurationNote, ...] = ()
    policy_flags: tuple[PolicyFlag, ...] = ()

    @property
    def excluding_notes(self) -> tuple[CurationNote, ...]:
        return tuple(n for n in self.notes if n.excludes)

    @property
    def advisory_notes(self) -> tuple[CurationNote, ...]:
        """Recorded and shown, but the photo is still in the film."""
        return tuple(n for n in self.notes if not n.excludes)

    @property
    def reasons(self) -> tuple[str, ...]:
        """Why the photo is out. Empty for a photo that is in, even a flagged one."""
        return tuple(n.explanation for n in self.excluding_notes)

    @property
    def advisories(self) -> tuple[str, ...]:
        return tuple(n.explanation for n in self.advisory_notes)

    @property
    def codes(self) -> frozenset[ExclusionCode]:
        """Which layer(s) kept this photo out."""
        return frozenset(n.code for n in self.excluding_notes)

    @property
    def flagged_codes(self) -> frozenset[ExclusionCode]:
        """Every layer that had something to say, deciding or not."""
        return frozenset(n.code for n in self.notes)


@dataclass(frozen=True)
class CurationResult:
    """Gate A's payload: every photo accounted for, in a deterministic order."""

    verdicts: tuple[PhotoVerdict, ...]
    allowed: tuple[PhotoAnalysis, ...]
    excluded: tuple[PhotoAnalysis, ...]

    def verdict_for(self, asset_id: str) -> PhotoVerdict:
        for v in self.verdicts:
            if v.asset_id == asset_id:
                return v
        raise KeyError(asset_id)

    @property
    def excluded_ids(self) -> tuple[str, ...]:
        return tuple(a.asset_id for a in self.excluded)

    @property
    def allowed_ids(self) -> tuple[str, ...]:
        return tuple(a.asset_id for a in self.allowed)

    @property
    def flagged_ids(self) -> tuple[str, ...]:
        """Allowed photos that still carry a note — what Gate A should draw attention to."""
        allowed = set(self.allowed_ids)
        return tuple(v.asset_id for v in self.verdicts if v.asset_id in allowed and v.notes)


_TONE_EXPLANATION: dict[Tone, str] = {
    Tone.SOMBER: "the occasion reads as somber (memorial, remembrance or mourning)",
    Tone.CEREMONIAL: "appears to be a commemorative or formal ceremony",
    Tone.CLINICAL: "appears to be a medical, first-aid or safety-training scene",
}


def _tone_note(tone: Tone, *, excludes: bool) -> CurationNote:
    """One sentence for a gated tone, and a different one for a merely reported tone.

    The wording is load-bearing: "excluded: …" for a photo that is out, plain description for
    a photo that is in. A photo the film kept must never be described to its owner as if it
    had been refused.
    """
    described = _TONE_EXPLANATION.get(tone, f"tone reads as {tone.value!r}")
    return CurationNote(
        code=ExclusionCode.TONE,
        rule_id=f"tone:{tone.value}",
        explanation=(
            f"excluded: {described}, which this film's policy pack asked to leave out"
            if excludes
            else f"flagged: {described}. Kept — this film's policy pack excludes no tone"
        ),
        severity=Severity.BLOCKING if excludes else Severity.DEGRADING,
        overridable=True,
        excludes=excludes,
    )


def evaluate_photo(
    analysis: PhotoAnalysis,
    policy: PolicyEngine,
    config: CurationConfig | None = None,
) -> PhotoVerdict:
    """Screen one photo. Every note carries prose a user can act on."""
    cfg = config or CurationConfig()
    notes: list[CurationNote] = []
    pinned = analysis.asset_id in cfg.always_include

    # -- layer 1: policy verdicts. Consumed, never re-decided. ------------- #
    flags = policy.evaluate_photo(analysis.to_photo_facts())
    for flag in flags:
        if not flag_excludes(flag):
            # Non-blocking, or a human overrode it at Gate A. Either way it stays on record
            # via `policy_flags` — an override is only auditable if the flag survives it.
            continue
        notes.append(
            CurationNote(
                code=ExclusionCode.POLICY,
                rule_id=flag.rule_id,
                explanation=f"excluded: {flag.reason}",
                severity=flag.severity,
                overridable=True,
            )
        )

    # -- layer 2: tone. Reported always; excluding only when the pack asked. -- #
    if analysis.tone is None:
        # The reversal, in one branch. This used to append a BLOCKING exclusion because
        # "unclassified MUST exclude" (docs/05 §2.1, since revised). It is now information:
        # the user is told the classifier was unsure and keeps the photo.
        notes.append(
            CurationNote(
                code=ExclusionCode.UNCLASSIFIED_TONE,
                rule_id="tone:unclassified",
                explanation=(
                    "flagged: we could not classify this photo's tone with confidence "
                    f"({analysis.tone_confidence:.2f}). Kept — worth a look before it goes "
                    "into the film"
                ),
                severity=Severity.COSMETIC,
                overridable=True,
                excludes=False,
            )
        )
    elif analysis.tone in cfg.excluding_tones:
        notes.append(_tone_note(analysis.tone, excludes=not pinned))
    elif analysis.tone in EXCLUDING_TONES:
        # The named set still means something — it is just advice here, because this film's
        # pack did not ask for the gate. A documentary wants exactly these photos.
        notes.append(_tone_note(analysis.tone, excludes=False))

    # -- usability floor: mechanical, not editorial. ------------------------ #
    if analysis.quality_score < cfg.min_quality_score:
        notes.append(
            CurationNote(
                code=ExclusionCode.UNUSABLE,
                rule_id="quality:floor",
                explanation=(
                    f"{'excluded' if not pinned else 'flagged'}: quality "
                    f"{analysis.quality_score:.2f} is below the usable floor of "
                    f"{cfg.min_quality_score:.2f}"
                ),
                severity=Severity.DEGRADING,
                overridable=True,
                excludes=not pinned,
            )
        )
    if cfg.require_people and analysis.people_count == 0:
        notes.append(
            CurationNote(
                code=ExclusionCode.UNUSABLE,
                rule_id="composition:no_people",
                explanation=(
                    f"{'excluded' if not pinned else 'flagged'}: nobody is visible and this "
                    "film's subject is people"
                ),
                severity=Severity.DEGRADING,
                overridable=True,
                excludes=not pinned,
            )
        )

    return PhotoVerdict(
        asset_id=analysis.asset_id,
        excluded=any(n.excludes for n in notes),
        notes=tuple(notes),
        policy_flags=tuple(flags),
    )


def curate(
    analyses: tuple[PhotoAnalysis, ...] | list[PhotoAnalysis],
    policy: PolicyEngine,
    config: CurationConfig | None = None,
) -> CurationResult:
    """Gate A over a whole corpus. Order is by asset id, so two runs agree exactly."""
    cfg = config or CurationConfig()
    ordered = sorted(analyses, key=lambda a: a.asset_id)
    verdicts = tuple(evaluate_photo(a, policy, cfg) for a in ordered)
    by_id = {v.asset_id: v for v in verdicts}
    return CurationResult(
        verdicts=verdicts,
        allowed=tuple(a for a in ordered if not by_id[a.asset_id].excluded),
        excluded=tuple(a for a in ordered if by_id[a.asset_id].excluded),
    )
