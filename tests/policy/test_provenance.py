"""Provenance is an invariant, not a plan feature (docs/05 §5)."""

from __future__ import annotations

from datetime import UTC, datetime

import pytest

from pfs_policy import (
    REQUIRED_FIELDS,
    RULE_ATTACH_PROVENANCE,
    TenantPolicyEngine,
    build_manifest,
    verify_provenance,
)

NOW = datetime(2026, 1, 1, 12, 0, tzinfo=UTC)


def manifest():
    return build_manifest(
        generated_by="PFS",
        models=("minimax-h3",),
        source_photo_count=23,
        created_at=NOW,
        render_id="render_01",
    )


def test_a_manifest_carries_every_required_field() -> None:
    assertion = manifest().as_assertion()
    for field in REQUIRED_FIELDS:
        assert assertion.get(field), field
    assert assertion["models"] == ["minimax-h3"]
    assert assertion["created_at"] == NOW.isoformat()


def test_a_complete_assertion_passes() -> None:
    assert verify_provenance(manifest().as_assertion(), render_id="render_01").is_allowed


def test_a_missing_assertion_blocks_the_render() -> None:
    result = verify_provenance(None, render_id="render_01")
    assert not result.is_allowed
    flag = result.flag(RULE_ATTACH_PROVENANCE)
    assert flag is not None
    assert flag.overridable is False
    for field in REQUIRED_FIELDS:
        assert field in flag.evidence


@pytest.mark.parametrize("field", REQUIRED_FIELDS)
def test_each_missing_field_blocks(field: str) -> None:
    assertion = manifest().as_assertion()
    assertion[field] = ""
    result = verify_provenance(assertion, render_id="render_01")
    assert not result.is_allowed
    flag = result.flag(RULE_ATTACH_PROVENANCE)
    assert flag is not None and field in flag.evidence


def test_the_watermark_is_a_plan_choice_but_metadata_is_not() -> None:
    plain = build_manifest(
        generated_by="PFS", models=("minimax-h3",), source_photo_count=23, created_at=NOW
    )
    assert plain.watermark_visible is False
    assert verify_provenance(plain.as_assertion(), render_id="r").is_allowed


def test_the_engine_gates_on_provenance(engine: TenantPolicyEngine) -> None:
    assert not engine.verify_render_provenance({}, render_id="render_01").is_allowed
    assert engine.verify_render_provenance(
        manifest().as_assertion(), render_id="render_01"
    ).is_allowed
