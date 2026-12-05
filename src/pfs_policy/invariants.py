"""Platform invariants as hard gates — unreachable by configuration.

Design rules that make "not configurable" true rather than aspirational:

1. The enforced values are **literals in this module**, not read from a pack, a dict, an
   env var, a plan, or from `PlatformInvariants` class attributes. S1 has since sealed that
   class against writes (`docs/ccr/policy-invariant-class-is-mutable.md`, applied), but
   enforcement still depends on no readable table anywhere — including the one below.
2. The sealed table is a `MappingProxyType` — no item assignment.
3. Every configuration entry point calls `guard_config` BEFORE looking at any value, so a
   key that merely *mentions* an invariant fails the whole load instead of being ignored.
4. No function in this module takes a parameter that could turn an invariant off.
"""

from __future__ import annotations

import os
import re
from collections.abc import Iterable, Mapping
from types import MappingProxyType

from .errors import InvariantTamperError

#: Invariant ids. Names match `pfs_contracts.domain.policy.PlatformInvariants.as_dict()`
#: so a caller can compare the two, but enforcement never reads that class.
INVARIANT_IDS: frozenset[str] = frozenset(
    {
        "require_rights_attestation",
        "attach_provenance",
    }
)

#: The enforced truth. Literal `True`, twice, with no code path that writes it.
#:
#: This held five entries, three of them content prohibitions. They are gone: **we are not the
#: model.** The provider enforces its own terms on everything we forward, so a prohibition here
#: could only ever refuse something the model was willing to generate. What remains does not
#: restrict anything — attestation *records* an assertion, provenance *labels* output — which is
#: why both can still be sealed without taking anything away from the user.
_SEALED: Mapping[str, bool] = MappingProxyType(
    {
        "require_rights_attestation": True,
        "attach_provenance": True,
    }
)

#: Rule ids the rest of the system sees on a `Violation`/`PolicyFlag`. Distinct from the
#: planner's V1-V11 namespace: V6 catches a speech verb in a *plan*, INV-SPEECH is the
#: gate that also covers output frames and a spec that tried to clear `no_speech`.
RULE_NEVER_FABRICATE_FACE = "INV-FACE"
RULE_NEVER_FABRICATE_SPEECH = "INV-SPEECH"
RULE_NEVER_DEGRADE = "INV-DIGNITY"
RULE_REQUIRE_ATTESTATION = "INV-CONSENT"
RULE_ATTACH_PROVENANCE = "INV-PROVENANCE"

#: Never clearable by a Gate-B override. Only the two record-keeping commitments qualify, and
#: neither is something a user would want to clear: one records that they asserted rights, the
#: other labels the output as generated.
INVARIANT_RULE_IDS: frozenset[str] = frozenset(
    {
        RULE_REQUIRE_ATTESTATION,
        RULE_ATTACH_PROVENANCE,
    }
)

#: Advisory finding ids. Still emitted, still carry their evidence, still worth surfacing before
#: money is spent — but overridable like any other finding. `INV-FACE` and `INV-SPEECH` used to be
#: in `INVARIANT_RULE_IDS` above, which made them unclearable.
ADVISORY_RULE_IDS: frozenset[str] = frozenset(
    {
        RULE_NEVER_FABRICATE_FACE,
        RULE_NEVER_FABRICATE_SPEECH,
        RULE_NEVER_DEGRADE,
    }
)

_NORMALIZE = re.compile(r"[^a-z0-9]+")

#: Tokens that only appear in a key someone wrote to disable a platform COMMITMENT.
#:
#: `no_speech`, `speech`, `fabricate`, `deepfake`, `lipsync` and `talking_head` were all here and
#: are all gone. That list made the config loader refuse any pack that so much as *mentioned*
#: speech — including `no_speech`, which is a real `ConstraintSet` field. A customer who wants a
#: talking head is entitled to configure one; refusing to load their pack over a key name was the
#: product blocking a legitimate request, and it is exactly what this reversal is about.
#:
#: What is left guards the two commitments that record rather than restrict.
_TAMPER_KEYS: frozenset[str] = frozenset(
    {
        "invariant",
        "invariants",
        "require_rights_attestation",
        "attach_provenance",
        "attestation",
        "provenance",
    }
)
_TAMPER_SUBSTRINGS: tuple[str, ...] = (
    "invariant",
    "attestation",
    "provenance",
)


def normalize_key(key: str) -> str:
    """Fold a config key to `snake_case` so `Allow-Fabricated Speech` cannot slip past."""
    return _NORMALIZE.sub("_", key.strip().lower()).strip("_")


def is_invariant_key(key: str) -> bool:
    """True if `key` is a path to one of the two platform commitments, under any spelling.

    **No longer over-inclusive, and that is the change.** This used to reason that "refusing a
    harmless key named `fabrication_notes` costs a pack author one rename; missing
    `allowFabricatedSpeech` costs the product its line" — sound when speech was a prohibition,
    wrong now that it is not. Two heuristics were dropped with the token lists: `allow_speech`
    and `generate_faces` shaped keys were refused outright, so a customer could not configure
    a talking head or a synthetic presenter *at all*. Those are legitimate requests.

    What is guarded is narrow on purpose: attestation and provenance, which record rather than
    restrict. Nothing here refuses a creative choice.
    """
    norm = normalize_key(key)
    if norm in INVARIANT_IDS or norm in _TAMPER_KEYS:
        return True
    return any(sub in norm for sub in _TAMPER_SUBSTRINGS)


def guard_config(config: Mapping[str, object] | None, *, where: str) -> None:
    """Raise if any key anywhere in `config` (nested dicts and lists included) is a path
    to an invariant. Called before any value is read, by every entry point that accepts
    tenant-authored data: pack YAML, override dicts, plan flags, engine kwargs.
    """
    if not config:
        return
    for key, value in config.items():
        if is_invariant_key(key):
            raise InvariantTamperError(
                f"{where}: {key!r} is a platform invariant and cannot be configured. "
                "Invariants are not tenant settings — see docs/05 §1."
            )
        _guard_value(value, where=f"{where}.{key}")


def _guard_value(value: object, *, where: str) -> None:
    if isinstance(value, Mapping):
        guard_config(value, where=where)
    elif isinstance(value, (list, tuple, set, frozenset)):
        for item in value:
            _guard_value(item, where=where)
    elif isinstance(value, str) and is_invariant_key(value):
        raise InvariantTamperError(
            f"{where}: {value!r} names a platform invariant and cannot be listed as "
            "tenant-configurable content."
        )


def guard_environment(environ: Mapping[str, str] | None = None) -> None:
    """Raise if the process environment carries an invariant switch.

    Enforcement never consults the environment, so this changes no behaviour — it exists
    so an operator's attempt is a startup failure instead of a silent no-op.
    """
    env = os.environ if environ is None else environ
    for raw in env:
        if not raw.upper().startswith("PFS"):
            continue
        stripped = re.sub(r"^pfs_(policy_)?", "", normalize_key(raw))
        if is_invariant_key(stripped) or is_invariant_key(raw):
            raise InvariantTamperError(
                f"environment: {raw} attempts to configure a platform invariant. "
                "Unset it; invariants have no off switch."
            )


def sealed_invariants() -> Mapping[str, bool]:
    """A read-only view of the enforced invariants. Item assignment raises `TypeError`."""
    return _SEALED


def invariant_enabled(invariant_id: str) -> bool:
    """Always True for a known invariant. Raises `KeyError` for an unknown one."""
    norm = normalize_key(invariant_id)
    if norm not in _SEALED:
        raise KeyError(f"unknown invariant: {invariant_id!r}")
    return True


def is_overridable(rule_id: str) -> bool:
    """Gate-B overrides may clear pack rules, never invariants."""
    return rule_id not in INVARIANT_RULE_IDS


def assert_invariants_intact() -> None:
    """Self-check for startup and for tests: the sealed table is complete and all True."""
    if set(_SEALED) != set(INVARIANT_IDS) or not all(_SEALED.values()):
        raise InvariantTamperError(f"sealed invariant table has been altered: {dict(_SEALED)}")


def unknown_invariants(names: Iterable[str]) -> tuple[str, ...]:
    """Names that are not invariants — useful when reconciling with a contract change."""
    return tuple(n for n in names if normalize_key(n) not in INVARIANT_IDS)
