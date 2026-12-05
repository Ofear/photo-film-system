"""Consent records and retention (docs/05 §4, docs/03 §2)."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest

from pfs_policy import (
    RETENTION_DAYS,
    RULE_REQUIRE_ATTESTATION,
    ConsentLedger,
    ConsentRecord,
    ConsentScope,
    LawfulBasis,
    MissingConsentError,
    RetainedArtifact,
    RetentionClass,
    TenantPolicyEngine,
    expires_at,
    purge_due,
)

NOW = datetime(2026, 1, 1, 12, 0, tzinfo=UTC)
PROJECT = "proj-2026-newyear"


def attested_ledger() -> ConsentLedger:
    ledger = ConsentLedger()
    ledger.attest_project(
        record_id="c1",
        tenant_id="dairyco",
        project_id=PROJECT,
        attested_by="ofir@dairyco.example",
        attested_at=NOW,
        source_ip="10.0.0.7",
        notes="blocking checkbox at project creation",
    )
    return ledger


def test_generation_is_refused_without_a_rights_attestation() -> None:
    ledger = ConsentLedger()
    assert ledger.has_attestation(PROJECT) is False
    with pytest.raises(MissingConsentError):
        ledger.require_attestation(PROJECT)
    result = ledger.verify_project(PROJECT)
    assert not result.is_allowed
    flag = result.flag(RULE_REQUIRE_ATTESTATION)
    assert flag is not None
    assert flag.overridable is False


def test_an_attestation_records_who_when_scope_and_ip() -> None:
    record = attested_ledger().require_attestation(PROJECT)
    assert record.attested_by == "ofir@dairyco.example"
    assert record.attested_at == NOW
    assert record.scope is ConsentScope.RIGHTS_ATTESTATION
    assert record.source_ip == "10.0.0.7"
    assert record.lawful_basis is LawfulBasis.LEGITIMATE_INTEREST


def test_a_record_per_identifiable_person() -> None:
    ledger = attested_ledger()
    for i, subject in enumerate(("face_cluster_01", "face_cluster_02")):
        ledger.record_person(
            record_id=f"p{i}",
            tenant_id="dairyco",
            project_id=PROJECT,
            subject_id=subject,
            attested_by="hr@dairyco.example",
            attested_at=NOW,
        )
    assert ledger.is_permitted(PROJECT, "face_cluster_01")
    assert ledger.missing_subjects(PROJECT, ["face_cluster_01", "face_cluster_03"]) == (
        "face_cluster_03",
    )
    result = ledger.verify_project(PROJECT, ["face_cluster_01", "face_cluster_02"])
    assert result.is_allowed


def test_an_unrecorded_person_blocks_the_project() -> None:
    result = attested_ledger().verify_project(PROJECT, ["face_cluster_09"])
    assert not result.is_allowed
    flag = result.flag(RULE_REQUIRE_ATTESTATION)
    assert flag is not None
    assert "face_cluster_09" in flag.evidence


def test_a_person_record_needs_a_subject_id() -> None:
    with pytest.raises(ValueError, match="subject_id"):
        attested_ledger().record_person(
            record_id="p9",
            tenant_id="dairyco",
            project_id=PROJECT,
            subject_id="",
            attested_by="hr@dairyco.example",
            attested_at=NOW,
        )


def test_per_person_opt_out_appends_rather_than_edits() -> None:
    ledger = attested_ledger()
    ledger.record_person(
        record_id="p1",
        tenant_id="dairyco",
        project_id=PROJECT,
        subject_id="face_cluster_01",
        attested_by="hr@dairyco.example",
        attested_at=NOW,
    )
    before = len(ledger.events)
    ledger.revoke_person(
        record_id="p1-revoked",
        project_id=PROJECT,
        subject_id="face_cluster_01",
        revoked_at=NOW + timedelta(days=1),
        requested_by="employee@dairyco.example",
    )
    assert len(ledger.events) == before + 1
    assert ledger.events[before - 1].revoked_at is None  # the original event is untouched
    assert ledger.is_permitted(PROJECT, "face_cluster_01") is False
    assert ledger.verify_project(PROJECT, ["face_cluster_01"]).is_allowed is False


def test_revoking_an_unknown_person_raises() -> None:
    with pytest.raises(MissingConsentError):
        attested_ledger().revoke_person(
            record_id="x",
            project_id=PROJECT,
            subject_id="nobody",
            revoked_at=NOW,
            requested_by="a@b.example",
        )


def test_records_are_scoped_by_project() -> None:
    ledger = attested_ledger()
    ledger.attest_project(
        record_id="c2",
        tenant_id="dairyco",
        project_id="other-project",
        attested_by="ofir@dairyco.example",
        attested_at=NOW,
    )
    assert len(ledger.for_project(PROJECT)) == 1
    assert ledger.for_subject(PROJECT, "face_cluster_01") == ()


def test_timestamps_must_be_timezone_aware() -> None:
    with pytest.raises(ValueError, match="timezone-aware"):
        ConsentRecord(
            record_id="c",
            tenant_id="t",
            project_id=PROJECT,
            scope=ConsentScope.RIGHTS_ATTESTATION,
            lawful_basis=LawfulBasis.CONSENT,
            attested_by="a",
            attested_at=datetime(2026, 1, 1, 12, 0),
        )


def test_retention_defaults_match_the_data_model() -> None:
    assert RETENTION_DAYS[RetentionClass.ORIGINALS] == 30
    assert RETENTION_DAYS[RetentionClass.GENERATIONS_REJECTED] == 14
    assert RETENTION_DAYS[RetentionClass.ANCHORS] is None
    assert RETENTION_DAYS[RetentionClass.RENDERS] is None


def test_expires_at_and_purge_due() -> None:
    original = RetainedArtifact(
        artifact_id="image78.jpg", retention_class=RetentionClass.ORIGINALS, created_at=NOW
    )
    rejected = RetainedArtifact(
        artifact_id="clip_14b.mp4",
        retention_class=RetentionClass.GENERATIONS_REJECTED,
        created_at=NOW,
    )
    anchor = RetainedArtifact(
        artifact_id="chain_07.png", retention_class=RetentionClass.ANCHORS, created_at=NOW
    )
    assert expires_at(original) == NOW + timedelta(days=30)
    assert expires_at(anchor) is None

    artifacts = [original, rejected, anchor]
    assert purge_due(artifacts, NOW + timedelta(days=13)) == ()
    assert purge_due(artifacts, NOW + timedelta(days=14)) == ("clip_14b.mp4",)
    assert purge_due(artifacts, NOW + timedelta(days=31)) == ("image78.jpg", "clip_14b.mp4")


def test_purge_due_requires_an_aware_now() -> None:
    with pytest.raises(ValueError, match="timezone-aware"):
        purge_due([], datetime(2026, 1, 1))


def test_the_engine_gates_on_consent(engine: TenantPolicyEngine) -> None:
    assert not engine.verify_project_consent(ConsentLedger(), PROJECT).is_allowed
    assert engine.verify_project_consent(attested_ledger(), PROJECT).is_allowed
