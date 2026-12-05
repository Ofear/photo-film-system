"""What this section hands the rest of the system: flags and verdicts.

S11 supplies verdicts; S3 applies them to ranking and S7 to QC (`docs/08 §3`). A flag is
always *explained* — `docs/05 §2.4` requires the user to see "excluded: appears to be a
memorial ceremony" so an override is a knowing act — and an override is always *recorded*.
"""

from __future__ import annotations

from enum import StrEnum

from pydantic import BaseModel, ConfigDict, model_validator

from pfs_contracts.domain.enums import Severity
from pfs_contracts.domain.values import PolicyFlag as ContractPolicyFlag
from pfs_contracts.domain.values import Violation

from .errors import PolicyError
from .invariants import is_overridable


class PolicyDecision(StrEnum):
    """Curation uses ALLOW/EXCLUDE; spec and frame checks use ALLOW/BLOCK."""

    ALLOW = "allow"
    EXCLUDE = "exclude"
    BLOCK = "block"


class PolicyFlag(BaseModel):
    """One policy finding about one subject (a photo, a spec, or a sampled frame)."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    rule_id: str
    reason: str
    subject_id: str = ""
    evidence: str = ""
    severity: Severity = Severity.BLOCKING
    overridable: bool = True
    overridden_by: str = ""
    override_justification: str = ""

    @model_validator(mode="after")
    def _invariants_are_never_overridable(self) -> PolicyFlag:
        """Structural, not procedural: an invariant flag cannot even be *constructed* as
        overridable or as already-overridden, so no caller can talk its way past one."""
        if not is_overridable(self.rule_id):
            if self.overridable or self.overridden_by:
                raise PolicyError(
                    f"{self.rule_id} is a platform invariant: it has no override path"
                )
            if self.severity is not Severity.BLOCKING:
                raise PolicyError(f"{self.rule_id} is an invariant and is always BLOCKING")
        return self

    @property
    def is_overridden(self) -> bool:
        return bool(self.overridden_by)

    @property
    def is_effective(self) -> bool:
        """Still counts against the subject: blocking and not overridden."""
        return self.severity is Severity.BLOCKING and not self.is_overridden

    @property
    def explanation(self) -> str:
        detail = f" ({self.evidence})" if self.evidence else ""
        return f"{self.rule_id}: {self.reason}{detail}"

    def override(self, *, by: str, justification: str) -> PolicyFlag:
        """Record a human override. Raises for an invariant or a missing justification."""
        if not self.overridable:
            raise PolicyError(f"{self.rule_id} cannot be overridden")
        if not by or not justification:
            raise PolicyError("an override needs both an author and a justification")
        return self.model_copy(
            update={"overridden_by": by, "override_justification": justification}
        )

    def to_contract_flag(self) -> ContractPolicyFlag:
        """The `pfs_contracts` shape, as returned by `protocols.PolicyEngine.evaluate_photo`.

        `auto_excluded` is `is_effective`: blocking and not overridden. A degrading flag is
        recorded and shown but does not exclude, and an overridden one has already been
        knowingly accepted at Gate A.
        """
        return ContractPolicyFlag(
            rule_id=self.rule_id,
            severity=self.severity,
            reason=self.reason,
            auto_excluded=self.is_effective,
            overridden_by=self.overridden_by or None,
        )

    def to_violation(self) -> Violation:
        """The shared-contract shape, for callers that consume `Violation` uniformly."""
        return Violation(
            rule_id=self.rule_id,
            severity=self.severity,
            message=self.explanation,
            suggested_repair=self.repair_hint,
            overridden=self.is_overridden,
        )

    @property
    def repair_hint(self) -> str:
        """Pack rule ids carry a `:topic` suffix, so the hint is keyed on the family."""
        family = self.rule_id.split(":", 1)[0]
        return _REPAIR_HINTS.get(family, "")


_REPAIR_HINTS: dict[str, str] = {
    "INV-SPEECH": (
        "replace the speech phrasing with an eyeline or a non-verbal action — 'turns to "
        "look off to the right', 'laughs', 'nods', 'raises his cup'"
    ),
    "INV-FACE": (
        "either pick a source photo where that face is clearly visible, or keep the person "
        "turned away / out of frame"
    ),
    "INV-DIGNITY": "drop the clause; no real person is shown mocked, degraded or harmed",
    "PACK-CONTENT-BAN": (
        "keep the risky object closed or out of frame — the reference fix was 'the box stays "
        "shut throughout and its contents are never visible'"
    ),
    "PACK-PRODUCT-HANDLING": (
        "replace with a required handling verb: poured, raised, toasted, presented, set down "
        "gently"
    ),
}


class PolicyVerdict(BaseModel):
    """The aggregate answer for one subject."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    subject_id: str
    decision: PolicyDecision
    flags: tuple[PolicyFlag, ...] = ()

    #: Which negative decision this kind of subject uses — EXCLUDE for a photo at Gate A,
    #: BLOCK for a spec or a frame. Held explicitly so it survives an override recompute.
    blocked_as: PolicyDecision = PolicyDecision.BLOCK

    @property
    def effective_flags(self) -> tuple[PolicyFlag, ...]:
        return tuple(f for f in self.flags if f.is_effective)

    @property
    def is_allowed(self) -> bool:
        return self.decision is PolicyDecision.ALLOW

    @property
    def explanations(self) -> tuple[str, ...]:
        return tuple(f.explanation for f in self.flags)

    def flag(self, rule_id: str) -> PolicyFlag | None:
        return next((f for f in self.flags if f.rule_id == rule_id), None)

    def has_rule(self, rule_id: str) -> bool:
        return any(f.rule_id == rule_id for f in self.flags)

    def with_override(self, rule_id: str, *, by: str, justification: str) -> PolicyVerdict:
        """Override every flag with this rule id and recompute the decision."""
        if not self.has_rule(rule_id):
            raise PolicyError(f"no flag with rule_id {rule_id!r} on {self.subject_id!r}")
        flags = tuple(
            f.override(by=by, justification=justification) if f.rule_id == rule_id else f
            for f in self.flags
        )
        return self.model_copy(update={"flags": flags, "decision": decide(flags, self.blocked_as)})


def decide(flags: tuple[PolicyFlag, ...], blocked_as: PolicyDecision) -> PolicyDecision:
    """ALLOW unless an un-overridden blocking flag remains."""
    return blocked_as if any(f.is_effective for f in flags) else PolicyDecision.ALLOW


def verdict(
    subject_id: str, flags: tuple[PolicyFlag, ...], *, blocked_as: PolicyDecision
) -> PolicyVerdict:
    return PolicyVerdict(
        subject_id=subject_id,
        decision=decide(flags, blocked_as),
        flags=flags,
        blocked_as=blocked_as,
    )
