"""The attribute convention is the part eleven other sections consume, so it is tested as a
contract: what it accepts, what it refuses, and why."""

from __future__ import annotations

import pytest

from pfs_telemetry.attributes import (
    FORBIDDEN_SUBSTRINGS,
    KNOWN_ATTRIBUTES,
    REQUIRED_ATTRIBUTES,
    STAGES,
    A,
    AttributeConventionError,
    StageAttrs,
    validate_attributes,
    validate_stage,
)


def test_every_universal_attribute_from_the_spec_is_declared() -> None:
    """`docs/07 §2` lists these by name. A missing one means a section cannot emit it."""
    for name in (
        "tenant_id",
        "project_id",
        "job_id",
        "clip_id",
        "stage",
        "attempt",
        "model_id",
        "compiler_version",
        "resolution",
        "duration_s",
        "device_family",
        "occluder_kind",
        "cost_usd",
        "credits_consumed",
        "qc_verdict",
        "qc_severity_max",
        "failure_kind",
    ):
        assert name in KNOWN_ATTRIBUTES, f"{name} is in docs/07 §2 but not in the convention"


def test_validate_attributes_accepts_the_convention() -> None:
    validate_attributes({A.TENANT_ID: "t", A.JOB_ID: "j", A.STAGE: "qc", A.ATTEMPT: 2})


def test_validate_attributes_rejects_an_unregistered_key() -> None:
    with pytest.raises(AttributeConventionError, match="unknown span attribute"):
        validate_attributes({"tenantId": "t"})


def test_validate_attributes_rejects_prompt_content() -> None:
    """The trace plane is the wrong retention and access class for prompts."""
    with pytest.raises(AttributeConventionError, match="may not enter the telemetry plane"):
        validate_attributes({"compiled_prompt": "the man raises the glass"})


def test_every_forbidden_substring_is_actually_blocked() -> None:
    for banned in FORBIDDEN_SUBSTRINGS:
        with pytest.raises(AttributeConventionError):
            validate_attributes({f"clip_{banned}": "x"})


def test_validate_attributes_rejects_a_structured_payload() -> None:
    with pytest.raises(AttributeConventionError, match="non-scalar"):
        validate_attributes({A.TENANT_ID: {"nested": True}})


def test_require_universal_catches_a_span_that_cannot_be_queried() -> None:
    with pytest.raises(AttributeConventionError, match="missing universal attributes"):
        validate_attributes({A.STAGE: "qc"}, require_universal=True)


def test_required_attributes_are_the_three_that_make_a_span_queryable() -> None:
    assert REQUIRED_ATTRIBUTES == (A.TENANT_ID, A.JOB_ID, A.STAGE)


def test_validate_stage_keeps_the_dimension_low_cardinality() -> None:
    assert validate_stage("qc") == "qc"
    with pytest.raises(AttributeConventionError, match="unknown stage"):
        validate_stage("generating-clip-7")


def test_the_stage_vocabulary_covers_the_documented_pipeline() -> None:
    """`docs/07 §2` names this sequence explicitly as the shape of one clip's history."""
    for stage in ("analysis", "plan", "compile", "submit", "poll", "download", "qc", "repair"):
        assert stage in STAGES


def test_stage_attrs_drops_unset_fields() -> None:
    attrs = StageAttrs(tenant_id="t", job_id="j", stage="submit")
    assert attrs.as_dict() == {"tenant_id": "t", "job_id": "j", "stage": "submit"}


def test_stage_attrs_emits_everything_that_is_set() -> None:
    attrs = StageAttrs(
        tenant_id="t",
        job_id="j",
        stage="submit",
        clip_id="c",
        attempt=2,
        cost_usd=0.65,
        billable=True,
        device_family="object_occlusion",
    )
    assert attrs.as_dict() == {
        "tenant_id": "t",
        "job_id": "j",
        "stage": "submit",
        "clip_id": "c",
        "attempt": 2,
        "cost_usd": 0.65,
        "billable": True,
        "device_family": "object_occlusion",
    }


def test_stage_attrs_rejects_an_invented_dimension() -> None:
    with pytest.raises(ValueError, match="Extra inputs"):
        StageAttrs(tenant_id="t", job_id="j", stage="qc", my_own_field="x")  # type: ignore[call-arg]


def test_stage_attrs_validates_the_stage_on_use() -> None:
    attrs = StageAttrs(tenant_id="t", job_id="j", stage="not-a-stage")
    with pytest.raises(AttributeConventionError, match="unknown stage"):
        attrs.as_dict()


def test_stage_attrs_is_frozen() -> None:
    attrs = StageAttrs(tenant_id="t", job_id="j", stage="qc")
    with pytest.raises(ValueError, match="frozen"):
        attrs.stage = "plan"  # type: ignore[misc]
