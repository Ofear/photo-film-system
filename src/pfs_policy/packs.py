"""Policy-pack schema and YAML loader.

A pack is *taste*: which topics a tenant excludes, which content it bans, how its product
must be handled. `docs/05 §1` draws the line — only the five entries in `invariants.py` are
platform invariants, because a different tenant legitimately has different exclusions. A
memorial-content exclusion belongs in a pack; the fabrication bans never do.

`ExclusionTopic` and `ContentBan` now live in the contract (S1 landed
`docs/ccr/policy-pack-needs-lexicons.md`), so this module no longer defines its own — it
imports and re-exports them, and the lexicons travel intact through `to_contract()` instead
of being flattened to ids.

What is still local, and why `to_contract()` has not been retired: `HandlingRule.forms` (the
contract's `ProductHandling.forbid` is still bare ids, and "crushed" does not match
"crushes"), `allowed_tones`, and `description`. Those three are the whole remaining delta.
"""

from __future__ import annotations

from collections.abc import Mapping
from pathlib import Path
from typing import Any

import yaml
from pydantic import BaseModel, ConfigDict, ValidationError, model_validator

from pfs_contracts.domain.policy import (
    ContentBan,
    ContentBanSpec,
    ExclusionTopic,
    ExclusionTopicSpec,
    PolicyPack,
    ProductHandling,
)

from .errors import PackAuthoringError
from .invariants import guard_config

__all__ = [
    "PACKS_DIR",
    "REFERENCE_PACK_ID",
    "Composition",
    "ContentBan",
    "ExclusionTopic",
    "HandlingRule",
    "PersonRules",
    "PolicyPackSpec",
    "ProductHandlingSpec",
    "TextRules",
    "bundled_pack_ids",
    "load_pack",
    "reference_pack",
]

PACKS_DIR = Path(__file__).parent / "packs"

#: The reference tenant: the Dairyco project's actual rules, expressed as data.
REFERENCE_PACK_ID = "dairyco-brand"


class Frozen(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")


def _lift_topic(spec: ExclusionTopicSpec) -> ExclusionTopic:
    """Accept the contract's bare-id shorthand, and never leave a flag unexplained.

    A bare id carries no lexicon and no sentence, so it can only fire on a declared topic
    label — and Gate A still has to say something. A generic sentence that admits the pack
    supplied none is better than an empty `reason`, which would ship a blank exclusion.
    """
    if isinstance(spec, ExclusionTopic):
        return spec if spec.reason else spec.model_copy(update={"reason": _bare_reason(spec.id)})
    return ExclusionTopic(id=spec, reason=_bare_reason(spec))


def _bare_reason(topic: str) -> str:
    return f"excluded: matches the {topic!r} exclusion (this pack supplied no reason text)"


def _lift_ban(spec: ContentBanSpec) -> ContentBan:
    if isinstance(spec, ContentBan):
        if spec.reason:
            return spec
        return spec.model_copy(update={"reason": _bare_ban_reason(spec.id)})
    return ContentBan(id=spec, reason=_bare_ban_reason(spec))


def _bare_ban_reason(ban: str) -> str:
    return f"content ban {ban!r} (this pack supplied no reason text or lexicon)"


class HandlingRule(Frozen):
    """One forbidden way to treat the product, with the surface forms to match."""

    id: str
    forms: tuple[str, ...] = ()

    @property
    def match_forms(self) -> tuple[str, ...]:
        return self.forms or (self.id,)


class ProductHandlingSpec(Frozen):
    forbid: tuple[HandlingRule, ...] = ()
    require: tuple[str, ...] = ()
    reason: str = "the product is never mishandled"


class PersonRules(Frozen):
    no_mockery: bool = True
    warm_tone_only: bool = True


class Composition(Frozen):
    subject: str = "people"
    max_effect_seconds_per_transition: float = 1.0


class TextRules(Frozen):
    latin_caps_only: bool = True
    min_resolution_for_text: str = "max"


class PolicyPackSpec(Frozen):
    """A tenant policy pack. Immutable; `with_overrides` returns a new pack."""

    pack_id: str
    description: str = ""

    #: Authored as full rules or as the contract's bare-id shorthand; both are normalised to
    #: the contract's `ExclusionTopic`/`ContentBan` on the way in, so the rest of this section
    #: never branches on which form a tenant used.
    exclusion_topics: tuple[ExclusionTopicSpec, ...] = ()
    content_bans: tuple[ContentBanSpec, ...] = ()
    product_handling: ProductHandlingSpec = ProductHandlingSpec()
    person_rules: PersonRules = PersonRules()
    composition: Composition = Composition()
    text: TextRules = TextRules()

    #: Tones this tenant accepts. Anything else — including an empty or unknown tone — is
    #: excluded by the conservative bias of `docs/05 §2.1`: a wrongly excluded photo costs
    #: one missing face, a wrongly included one costs an incident.
    allowed_tones: tuple[str, ...] = ()

    @model_validator(mode="after")
    def _normalise_rules(self) -> PolicyPackSpec:
        topics = tuple(_lift_topic(t) for t in self.exclusion_topics)
        bans = tuple(_lift_ban(b) for b in self.content_bans)
        if topics == self.exclusion_topics and bans == self.content_bans:
            return self
        return self.model_copy(update={"exclusion_topics": topics, "content_bans": bans})

    @property
    def topics(self) -> tuple[ExclusionTopic, ...]:
        """Normalised exclusion topics — always the full rule, never a bare id."""
        return tuple(_lift_topic(t) for t in self.exclusion_topics)

    @property
    def bans(self) -> tuple[ContentBan, ...]:
        return tuple(_lift_ban(b) for b in self.content_bans)

    def topic(self, wanted: str) -> ExclusionTopic | None:
        return next((t for t in self.topics if t.id == wanted), None)

    def ban(self, wanted: str) -> ContentBan | None:
        return next((b for b in self.bans if b.id == wanted), None)

    def to_contract(self) -> PolicyPack:
        """Project onto the shared contract type.

        No longer lossy on the rules themselves: since the lexicon CCR landed, the topics and
        bans pass through whole. It still exists for the three fields the contract has no home
        for — `HandlingRule.forms`, `allowed_tones`, `description`.
        """
        return PolicyPack(
            pack_id=self.pack_id,
            exclusion_topics=self.topics,
            content_bans=self.bans,
            product_handling=ProductHandling(
                forbid=tuple(r.id for r in self.product_handling.forbid),
                require=self.product_handling.require,
            ),
            no_mockery=self.person_rules.no_mockery,
            warm_tone_only=self.person_rules.warm_tone_only,
            subject=self.composition.subject,
            max_effect_seconds_per_transition=(
                self.composition.max_effect_seconds_per_transition
            ),
            latin_caps_only=self.text.latin_caps_only,
            min_resolution_for_text=self.text.min_resolution_for_text,
        )

    @classmethod
    def from_contract(cls, pack: PolicyPack, **extras: Any) -> PolicyPackSpec:
        """Build a spec from a shared `PolicyPack` — the shape other sections hold.

        Handling forms, allowed tones and the description have no contract home, so they are
        passed as `extras` or left at their defaults; everything else round-trips.
        """
        data: dict[str, Any] = {
            "pack_id": pack.pack_id,
            "exclusion_topics": pack.exclusion_topics,
            "content_bans": pack.content_bans,
            "product_handling": {
                "forbid": tuple({"id": rule} for rule in pack.product_handling.forbid),
                "require": pack.product_handling.require,
            },
            "person_rules": {
                "no_mockery": pack.no_mockery,
                "warm_tone_only": pack.warm_tone_only,
            },
            "composition": {
                "subject": pack.subject,
                "max_effect_seconds_per_transition": pack.max_effect_seconds_per_transition,
            },
            "text": {
                "latin_caps_only": pack.latin_caps_only,
                "min_resolution_for_text": pack.min_resolution_for_text,
            },
        }
        data.update(extras)
        return cls.from_mapping(data, where=f"contract pack {pack.pack_id!r}")

    @classmethod
    def from_mapping(cls, data: Mapping[str, Any], *, where: str = "pack") -> PolicyPackSpec:
        """Validate tenant-authored data. Invariant keys are refused before any read."""
        guard_config(data, where=where)
        try:
            return cls.model_validate(dict(data))
        except ValidationError as exc:
            raise PackAuthoringError(f"{where}: invalid policy pack — {exc}") from exc

    @classmethod
    def from_yaml(cls, text: str, *, where: str = "pack") -> PolicyPackSpec:
        try:
            data = yaml.safe_load(text)
        except yaml.YAMLError as exc:
            raise PackAuthoringError(f"{where}: could not parse YAML — {exc}") from exc
        if not isinstance(data, Mapping):
            raise PackAuthoringError(f"{where}: a pack must be a YAML mapping, got {type(data)}")
        return cls.from_mapping(data, where=where)

    @classmethod
    def from_path(cls, path: Path | str) -> PolicyPackSpec:
        file = Path(path)
        if not file.is_file():
            raise PackAuthoringError(f"no such policy pack file: {file}")
        return cls.from_yaml(file.read_text(encoding="utf-8"), where=file.name)

    def with_overrides(self, overrides: Mapping[str, Any]) -> PolicyPackSpec:
        """Return a new pack with tenant overrides applied (one level of nesting).

        Guarded first, so an override dict — the most obvious place to try to switch an
        invariant off — fails before a single value is read.
        """
        guard_config(overrides, where="overrides")
        data = self.model_dump()
        for key, value in overrides.items():
            current = data.get(key)
            if isinstance(current, dict) and isinstance(value, Mapping):
                data[key] = {**current, **value}
            else:
                data[key] = value
        return type(self).from_mapping(data, where="overrides")


def bundled_pack_ids() -> tuple[str, ...]:
    return tuple(sorted(p.stem for p in PACKS_DIR.glob("*.yaml")))


def load_pack(name_or_path: str | Path) -> PolicyPackSpec:
    """Load a bundled pack by id (`load_pack("dairyco-brand")`) or any pack by path."""
    candidate = PACKS_DIR / f"{name_or_path}.yaml"
    if candidate.is_file():
        return PolicyPackSpec.from_path(candidate)
    return PolicyPackSpec.from_path(name_or_path)


def reference_pack() -> PolicyPackSpec:
    """The Dairyco pack. Every rule in it traces to a real rejection."""
    return load_pack(REFERENCE_PACK_ID)
