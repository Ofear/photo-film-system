"""Span-attribute conventions — the shared vocabulary every section emits.

This module is the reason S12 exists as a *convention* rather than as a service. Per
`docs/08 §7 item 5`, the predictable failure of a multi-agent build is that everyone
under-instruments because "S12 owns telemetry". Span attributes are not ownable: each
section emits its own. What is ownable is the spelling.

Names are taken verbatim from `docs/07 §2` rather than re-namespaced to `pfs.*`. The doc is
what the other eleven sections read, and a telemetry package whose keys disagree with the
spec its readers follow produces two half-populated attribute sets — which is worse than
either one.

Use the constants, never the string literals::

    from pfs_telemetry.attributes import A, StageAttrs

    with stage_span(StageAttrs(tenant_id=t, job_id=j, stage="submit", clip_id=c, attempt=2)):
        ...

`validate_attributes` is the guard rail: it rejects an unregistered key (a typo produces a
silently unqueryable dimension) and refuses anything that would carry prompt or photo
content into the telemetry plane (`docs/07 §2`, logging rules).
"""

from __future__ import annotations

from typing import Any, Final

from pydantic import BaseModel, ConfigDict


class A:
    """Canonical attribute keys. `docs/07 §2`, universal span attributes."""

    # -- identity / position ------------------------------------------------ #
    TENANT_ID: Final = "tenant_id"
    PROJECT_ID: Final = "project_id"
    JOB_ID: Final = "job_id"
    CLIP_ID: Final = "clip_id"
    STAGE: Final = "stage"
    ATTEMPT: Final = "attempt"

    # -- what produced the artefact ---------------------------------------- #
    MODEL_ID: Final = "model_id"
    COMPILER_ID: Final = "compiler_id"
    COMPILER_VERSION: Final = "compiler_version"
    RESOLUTION: Final = "resolution"
    DURATION_S: Final = "duration_s"

    # -- creative shape: what makes traces analysable ---------------------- #
    DEVICE_FAMILY: Final = "device_family"
    OCCLUDER_KIND: Final = "occluder_kind"

    # -- money -------------------------------------------------------------- #
    COST_USD: Final = "cost_usd"
    CREDITS_CONSUMED: Final = "credits_consumed"
    BILLABLE: Final = "billable"

    # -- outcome ------------------------------------------------------------ #
    QC_VERDICT: Final = "qc_verdict"
    QC_SEVERITY_MAX: Final = "qc_severity_max"
    FAILURE_KIND: Final = "failure_kind"

    # -- transport / infrastructure ---------------------------------------- #
    QUEUE_TOPIC: Final = "queue.topic"
    QUEUE_MESSAGE_ID: Final = "queue.message_id"
    QUEUE_DEPTH: Final = "queue.depth"
    EXTERNAL_TASK_ID: Final = "external_task_id"
    PROVIDER_ID: Final = "provider_id"
    REPAIR_RULE: Final = "repair_rule"
    RULE_ID: Final = "rule_id"
    STEP_ID: Final = "step_id"
    ITEM_KEY: Final = "item_key"


#: Every key the convention knows about. An attribute outside this set is a typo until it is
#: added here deliberately — that is the point.
KNOWN_ATTRIBUTES: Final[frozenset[str]] = frozenset(
    v for k, v in vars(A).items() if not k.startswith("_") and isinstance(v, str)
)

#: The attributes that must be on *every* span a section emits. Anything narrower than this
#: cannot answer "which tenant's job was that?" without a join.
REQUIRED_ATTRIBUTES: Final[tuple[str, ...]] = (A.TENANT_ID, A.JOB_ID, A.STAGE)

#: Attribute names that would put prompt or photo content in the telemetry plane. Prompts
#: live in `transition_spec` (transactional) and the de-identified ledger (analytical); the
#: log/trace plane is the wrong retention class *and* the wrong access class for them.
FORBIDDEN_SUBSTRINGS: Final[tuple[str, ...]] = (
    "prompt",
    "photo",
    "image",
    "descriptor",
    "face",
    "person_name",
    "email",
    "caption",
)

#: The one canonical stage vocabulary. `stage` is a low-cardinality dimension used by every
#: dashboard and alert in the system; free-form stage strings break all of them at once.
STAGES: Final[tuple[str, ...]] = (
    "ingest",
    "analysis",
    "curation",
    "plan",
    "compile",
    "validate",
    "submit",
    "poll",
    "download",
    "qc",
    "repair",
    "accept",
    "assemble",
    "encode",
    "deliver",
    "gate",
    "api",
    "scheduler",
)


class AttributeConventionError(ValueError):
    """Raised when an attribute set violates the convention.

    A distinct type so a caller can choose to degrade (drop the attribute) rather than lose
    the span — but the default in this package is to raise, because a silently wrong
    dimension is discovered months later in a dashboard nobody trusts.
    """


def validate_attributes(attrs: dict[str, Any], *, require_universal: bool = False) -> None:
    """Reject typos, unregistered keys and content that must not enter telemetry.

    `require_universal` is off by default because a nested span inherits its parent's
    identity in the trace tree; it is on for the entry span of a stage, where the
    attributes are what make the trace queryable.
    """
    for key, value in attrs.items():
        lowered = key.lower()
        for banned in FORBIDDEN_SUBSTRINGS:
            if banned in lowered:
                raise AttributeConventionError(
                    f"attribute {key!r} may not enter the telemetry plane: "
                    f"prompts and photo content belong in transition_spec and the "
                    f"de-identified ledger (docs/07 §2)"
                )
        if key not in KNOWN_ATTRIBUTES:
            raise AttributeConventionError(
                f"unknown span attribute {key!r}; add it to pfs_telemetry.attributes.A "
                f"deliberately rather than inventing a dimension per section"
            )
        if value is not None and not isinstance(value, str | int | float | bool):
            raise AttributeConventionError(
                f"attribute {key!r} has non-scalar type {type(value).__name__}; "
                f"OTel attributes are scalars — structured payloads belong in the ledger"
            )
    if require_universal:
        missing = [k for k in REQUIRED_ATTRIBUTES if attrs.get(k) in (None, "")]
        if missing:
            raise AttributeConventionError(f"stage span is missing universal attributes: {missing}")


def validate_stage(stage: str) -> str:
    """Keep `stage` low-cardinality. Every dashboard groups by it."""
    if stage not in STAGES:
        raise AttributeConventionError(
            f"unknown stage {stage!r}; the vocabulary is fixed in "
            f"pfs_telemetry.attributes.STAGES so dashboards can group by it"
        )
    return stage


class StageAttrs(BaseModel):
    """The universal attribute set, as a typed object other sections can build.

    Frozen and `extra="forbid"`: a section adding an ad-hoc field here would be inventing a
    dimension, which is exactly what the convention exists to prevent.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    tenant_id: str
    job_id: str
    stage: str
    project_id: str | None = None
    clip_id: str | None = None
    attempt: int | None = None
    model_id: str | None = None
    compiler_id: str | None = None
    compiler_version: str | None = None
    resolution: str | None = None
    duration_s: float | None = None
    device_family: str | None = None
    occluder_kind: str | None = None
    cost_usd: float | None = None
    credits_consumed: float | None = None
    billable: bool | None = None
    qc_verdict: str | None = None
    qc_severity_max: str | None = None
    failure_kind: str | None = None
    provider_id: str | None = None
    external_task_id: str | None = None
    repair_rule: str | None = None
    step_id: str | None = None
    item_key: str | None = None

    def as_dict(self) -> dict[str, Any]:
        """Drop unset values — an attribute set to `None` is a queryable dimension with a
        useless value, and OTel rejects `None` anyway."""
        validate_stage(self.stage)
        attrs = {k: v for k, v in self.model_dump().items() if v is not None}
        validate_attributes(attrs, require_universal=True)
        return attrs


__all__ = [
    "FORBIDDEN_SUBSTRINGS",
    "KNOWN_ATTRIBUTES",
    "REQUIRED_ATTRIBUTES",
    "STAGES",
    "A",
    "AttributeConventionError",
    "StageAttrs",
    "validate_attributes",
    "validate_stage",
]
