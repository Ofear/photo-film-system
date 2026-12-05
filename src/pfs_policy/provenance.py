"""Provenance (`docs/05 §5`).

Films built this way are synthetic media of real people, so C2PA content credentials are
attached to every render: generated-by, models used, source-photo count, timestamp. A
visible watermark may be a plan tier; provenance metadata is not optional and is not a paid
feature — which is why it is an invariant with a gate rather than a pack field.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from datetime import datetime

from pydantic import BaseModel, ConfigDict

from pfs_contracts.domain.enums import Severity

from .invariants import RULE_ATTACH_PROVENANCE
from .verdicts import PolicyDecision, PolicyFlag, PolicyVerdict, verdict

REQUIRED_FIELDS: tuple[str, ...] = (
    "generated_by",
    "models",
    "source_photo_count",
    "created_at",
)


class ProvenanceManifest(BaseModel):
    """The C2PA assertion payload for one render."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    generated_by: str
    models: tuple[str, ...]
    source_photo_count: int
    created_at: datetime
    render_id: str = ""
    watermark_visible: bool = False

    def as_assertion(self) -> dict[str, object]:
        return {
            "generated_by": self.generated_by,
            "models": list(self.models),
            "source_photo_count": self.source_photo_count,
            "created_at": self.created_at.isoformat(),
            "render_id": self.render_id,
            "watermark_visible": self.watermark_visible,
        }


def build_manifest(
    *,
    generated_by: str,
    models: Sequence[str],
    source_photo_count: int,
    created_at: datetime,
    render_id: str = "",
    watermark_visible: bool = False,
) -> ProvenanceManifest:
    return ProvenanceManifest(
        generated_by=generated_by,
        models=tuple(models),
        source_photo_count=source_photo_count,
        created_at=created_at,
        render_id=render_id,
        watermark_visible=watermark_visible,
    )


def verify_provenance(assertion: Mapping[str, object] | None, *, render_id: str) -> PolicyVerdict:
    """Gate a render: blocking unless the assertion carries every required field."""
    missing: list[str] = []
    if not assertion:
        missing = list(REQUIRED_FIELDS)
    else:
        missing = [f for f in REQUIRED_FIELDS if not assertion.get(f)]
    flags: tuple[PolicyFlag, ...] = ()
    if missing:
        flags = (
            PolicyFlag(
                rule_id=RULE_ATTACH_PROVENANCE,
                subject_id=render_id,
                reason="every render carries C2PA content credentials; this one does not",
                evidence=f"missing: {', '.join(missing)}",
                severity=Severity.BLOCKING,
                overridable=False,
            ),
        )
    return verdict(render_id, flags, blocked_as=PolicyDecision.BLOCK)
