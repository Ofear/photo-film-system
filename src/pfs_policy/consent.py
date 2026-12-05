"""Consent records and retention (`docs/05 §4`, `docs/03 §2`).

This system generates video of real, identifiable people from photos they did not
necessarily know would be animated. That is processing personal data, and the output is
synthetic media of an identifiable person — so the record of *who attested to what, when,
from where* is part of the product, not paperwork.

The ledger is append-only. A revocation is a new event, never an edit: an audit trail you
can rewrite is not an audit trail.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from datetime import UTC, datetime, timedelta
from enum import StrEnum

from pydantic import BaseModel, ConfigDict, field_validator

from pfs_contracts.domain.enums import Severity

from .errors import MissingConsentError
from .invariants import RULE_REQUIRE_ATTESTATION
from .verdicts import PolicyDecision, PolicyFlag, PolicyVerdict, verdict


class ConsentScope(StrEnum):
    """`RIGHTS_ATTESTATION` is project-level and blocking; `PERSON_ANIMATION` is the
    per-identifiable-person record."""

    RIGHTS_ATTESTATION = "rights_attestation"
    PERSON_ANIMATION = "person_animation"


class LawfulBasis(StrEnum):
    """For employers this is typically legitimate interest plus internal notice — **not**
    consent-by-default (`docs/05 §4`)."""

    LEGITIMATE_INTEREST = "legitimate_interest"
    CONSENT = "consent"
    CONTRACT = "contract"


class RetentionClass(StrEnum):
    ORIGINALS = "originals"
    ANCHORS = "anchors"
    GENERATIONS_REJECTED = "generations_rejected"
    GENERATIONS_ACCEPTED = "generations_accepted"
    RENDERS = "renders"
    PROMPTS_DEIDENTIFIED = "prompts_deidentified"
    CONSENT_RECORDS = "consent_records"


#: Defaults from `docs/03 §2`. `None` means project lifetime / indefinite — no timer, purged
#: only by an explicit hard delete.
RETENTION_DAYS: Mapping[RetentionClass, int | None] = {
    RetentionClass.ORIGINALS: 30,
    RetentionClass.ANCHORS: None,
    RetentionClass.GENERATIONS_REJECTED: 14,
    RetentionClass.GENERATIONS_ACCEPTED: None,
    RetentionClass.RENDERS: None,
    RetentionClass.PROMPTS_DEIDENTIFIED: None,
    RetentionClass.CONSENT_RECORDS: None,
}


def _require_aware(value: datetime) -> datetime:
    if value.tzinfo is None:
        raise ValueError("timestamps must be timezone-aware; policy records are audit data")
    return value.astimezone(UTC)


class ConsentRecord(BaseModel):
    """One immutable consent event."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    record_id: str
    tenant_id: str
    project_id: str
    scope: ConsentScope
    lawful_basis: LawfulBasis
    attested_by: str
    attested_at: datetime
    source_ip: str = ""
    #: Face-cluster id or person id. Empty for a project-level rights attestation.
    subject_id: str = ""
    notes: str = ""
    revoked_at: datetime | None = None

    @field_validator("attested_at", "revoked_at")
    @classmethod
    def _aware(cls, value: datetime | None) -> datetime | None:
        return None if value is None else _require_aware(value)

    @property
    def is_revocation(self) -> bool:
        return self.revoked_at is not None


class RetainedArtifact(BaseModel):
    """Anything with a retention clock: an original, an anchor, a generation, a render."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    artifact_id: str
    retention_class: RetentionClass
    created_at: datetime
    project_id: str = ""

    @field_validator("created_at")
    @classmethod
    def _aware(cls, value: datetime) -> datetime:
        return _require_aware(value)


def expires_at(artifact: RetainedArtifact) -> datetime | None:
    """When this artifact must be purged, or None for project-lifetime retention."""
    days = RETENTION_DAYS[artifact.retention_class]
    return None if days is None else artifact.created_at + timedelta(days=days)


def purge_due(artifacts: Iterable[RetainedArtifact], now: datetime) -> tuple[str, ...]:
    """Ids whose retention window has elapsed by `now`."""
    moment = _require_aware(now)
    due: list[str] = []
    for artifact in artifacts:
        deadline = expires_at(artifact)
        if deadline is not None and deadline <= moment:
            due.append(artifact.artifact_id)
    return tuple(due)


class ConsentLedger:
    """Append-only consent store. In-memory here; S9 persists the same events."""

    def __init__(self) -> None:
        self._events: list[ConsentRecord] = []

    @property
    def events(self) -> tuple[ConsentRecord, ...]:
        """The full audit trail, oldest first."""
        return tuple(self._events)

    def append(self, record: ConsentRecord) -> ConsentRecord:
        self._events.append(record)
        return record

    def attest_project(
        self,
        *,
        record_id: str,
        tenant_id: str,
        project_id: str,
        attested_by: str,
        attested_at: datetime,
        lawful_basis: LawfulBasis = LawfulBasis.LEGITIMATE_INTEREST,
        source_ip: str = "",
        notes: str = "",
    ) -> ConsentRecord:
        """The blocking rights attestation at project creation."""
        return self.append(
            ConsentRecord(
                record_id=record_id,
                tenant_id=tenant_id,
                project_id=project_id,
                scope=ConsentScope.RIGHTS_ATTESTATION,
                lawful_basis=lawful_basis,
                attested_by=attested_by,
                attested_at=attested_at,
                source_ip=source_ip,
                notes=notes,
            )
        )

    def record_person(
        self,
        *,
        record_id: str,
        tenant_id: str,
        project_id: str,
        subject_id: str,
        attested_by: str,
        attested_at: datetime,
        lawful_basis: LawfulBasis = LawfulBasis.LEGITIMATE_INTEREST,
        source_ip: str = "",
        notes: str = "",
    ) -> ConsentRecord:
        """One record per identifiable person whose likeness will be animated."""
        if not subject_id:
            raise ValueError("a person record needs a subject_id (face-cluster or person id)")
        return self.append(
            ConsentRecord(
                record_id=record_id,
                tenant_id=tenant_id,
                project_id=project_id,
                subject_id=subject_id,
                scope=ConsentScope.PERSON_ANIMATION,
                lawful_basis=lawful_basis,
                attested_by=attested_by,
                attested_at=attested_at,
                source_ip=source_ip,
                notes=notes,
            )
        )

    def revoke_person(
        self,
        *,
        record_id: str,
        project_id: str,
        subject_id: str,
        revoked_at: datetime,
        requested_by: str,
        notes: str = "",
    ) -> ConsentRecord:
        """Per-person opt-out. Appends a revocation event; nothing is edited."""
        existing = self.for_subject(project_id, subject_id)
        if not existing:
            raise MissingConsentError(
                f"no consent record for {subject_id!r} in project {project_id!r} to revoke"
            )
        latest = existing[-1]
        return self.append(
            latest.model_copy(
                update={
                    "record_id": record_id,
                    "attested_by": requested_by,
                    "attested_at": revoked_at,
                    "revoked_at": revoked_at,
                    "notes": notes or "per-person opt-out",
                }
            )
        )

    def for_project(self, project_id: str) -> tuple[ConsentRecord, ...]:
        return tuple(e for e in self._events if e.project_id == project_id)

    def for_subject(self, project_id: str, subject_id: str) -> tuple[ConsentRecord, ...]:
        return tuple(
            e
            for e in self._events
            if e.project_id == project_id
            and e.subject_id == subject_id
            and e.scope is ConsentScope.PERSON_ANIMATION
        )

    def has_attestation(self, project_id: str) -> bool:
        return any(
            e.scope is ConsentScope.RIGHTS_ATTESTATION and not e.is_revocation
            for e in self.for_project(project_id)
        )

    def require_attestation(self, project_id: str) -> ConsentRecord:
        """Raise unless the project carries a live rights attestation."""
        live = [
            e
            for e in self.for_project(project_id)
            if e.scope is ConsentScope.RIGHTS_ATTESTATION and not e.is_revocation
        ]
        if not live:
            raise MissingConsentError(
                f"project {project_id!r} has no rights attestation; generation is refused"
            )
        return live[-1]

    def is_permitted(self, project_id: str, subject_id: str) -> bool:
        """True when the person has a record and has not opted out."""
        records = self.for_subject(project_id, subject_id)
        return bool(records) and not records[-1].is_revocation

    def missing_subjects(self, project_id: str, subject_ids: Iterable[str]) -> tuple[str, ...]:
        """Identifiable people with no live consent record — animate none of them."""
        return tuple(s for s in subject_ids if not self.is_permitted(project_id, s))

    def verify_project(
        self, project_id: str, subject_ids: Iterable[str] = ()
    ) -> PolicyVerdict:
        """Invariant verdict: rights attestation present, every person accounted for."""
        flags: list[PolicyFlag] = []
        if not self.has_attestation(project_id):
            flags.append(
                PolicyFlag(
                    rule_id=RULE_REQUIRE_ATTESTATION,
                    subject_id=project_id,
                    reason="the uploader must attest to rights and consent before generation",
                    evidence="no rights_attestation record for this project",
                    severity=Severity.BLOCKING,
                    overridable=False,
                )
            )
        missing = self.missing_subjects(project_id, subject_ids)
        if missing:
            flags.append(
                PolicyFlag(
                    rule_id=RULE_REQUIRE_ATTESTATION,
                    subject_id=project_id,
                    reason=(
                        "every identifiable person needs a live consent record; these have "
                        "none or have opted out"
                    ),
                    evidence=", ".join(missing),
                    severity=Severity.BLOCKING,
                    overridable=False,
                )
            )
        return verdict(project_id, tuple(flags), blocked_as=PolicyDecision.BLOCK)
