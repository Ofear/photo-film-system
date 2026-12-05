"""PFS section S12: telemetry, monitoring and BI. See `docs/07` and `docs/08 §3`.

What this package is: **a convention plus the helpers that make following it easy.** Per
`docs/08 §3`, S12 must not touch business logic — instrumentation arrives through decorators,
middleware and context managers, and each section emits its own spans using the shared
attribute vocabulary in `attributes.py`.

Quick start for another section::

    from pfs_telemetry import StageAttrs, setup_telemetry, stage_span

    setup_telemetry("pfs-orchestrator")          # once, in the entrypoint

    attrs = StageAttrs(tenant_id=t, job_id=j, stage="submit", clip_id=c, attempt=1)
    with stage_span(attrs):
        ...                                       # your logic, unchanged

Crossing a queue, which is where a trace normally breaks::

    queue = TracedQueue(real_queue)               # injects W3C context on enqueue
    queue.enqueue("generate", payload)

    message_id, envelope = queue.dequeue("generate")
    with consume_span(attrs, envelope, topic="generate", message_id=message_id) as (span, body):
        ...                                       # `body` has no trace envelope in it

Recording a generation — **every** generation, billable or not::

    writer.record(GenerationOutcome(...))         # exactly one ledger_generation row

Module map:

===================  ============================================================
`attributes`         the span-attribute convention; the part other sections must read
`otel`               provider setup; no vendor exporter is imported here
`spans`              `stage_span`, `clip_span`, `@traced`, `annotate`
`propagation`        queue-propagated W3C context — one job, one trace
`middleware`         ASGI server spans and a queue-handler wrapper
`metrics`            the declared metric names and the instrument registry
`logs`               JSON logs, trace correlation, prompt redaction
`deidentify`         what makes indefinite prompt retention defensible (allow-list + heuristic)
`ledger`             `ledger_generation`: the row, the writer, and the BI queries
`alerts`             the seven alerts, as data and as an evaluator
`dashboards`         dashboards as code, with validation
`operator`           job list, step DAG, clip drill-down, actions, replay
`coverage`           the monitoring-requirement coverage report, self-checking
===================  ============================================================
"""

from .alerts import ALERTS, AlertEvent, AlertRule, AlertSeverity, Signals, evaluate, export_rules
from .attributes import A, StageAttrs, validate_attributes
from .coverage import COVERAGE, CoverageStatus, render_markdown, validate_coverage
from .dashboards import DASHBOARDS, Dashboard, Panel
from .dashboards import export as export_dashboards
from .dashboards import validate_all as validate_dashboards
from .deidentify import (
    DeidentConfig,
    Identifiers,
    deidentify_prompt,
    undeclared_name_candidates,
)
from .ledger import (
    GenerationOutcome,
    InMemoryLedgerRepository,
    LedgerRepository,
    LedgerRow,
    LedgerWriter,
)
from .logs import configure_logging, log_context, log_external_error
from .metrics import Instruments, M
from .middleware import TracingASGIMiddleware, traced_handler
from .operator import (
    ActionRequest,
    ClipDrilldown,
    JobDag,
    JobSummary,
    OperatorAction,
    StepNode,
    StepStatus,
    plan_replay,
    render_ascii,
    to_dot,
    to_json,
)
from .otel import Telemetry, in_memory_telemetry, setup_telemetry
from .propagation import (
    JobTrace,
    TracedQueue,
    consume_span,
    inject,
    job_trace,
    producer_span,
    start_job_trace,
)
from .spans import annotate, clip_span, stage_span, traced

__all__ = [
    "ALERTS",
    "COVERAGE",
    "DASHBOARDS",
    "A",
    "ActionRequest",
    "AlertEvent",
    "AlertRule",
    "AlertSeverity",
    "ClipDrilldown",
    "CoverageStatus",
    "Dashboard",
    "DeidentConfig",
    "GenerationOutcome",
    "Identifiers",
    "InMemoryLedgerRepository",
    "Instruments",
    "JobDag",
    "JobSummary",
    "JobTrace",
    "LedgerRepository",
    "LedgerRow",
    "LedgerWriter",
    "M",
    "OperatorAction",
    "Panel",
    "Signals",
    "StageAttrs",
    "StepNode",
    "StepStatus",
    "Telemetry",
    "TracedQueue",
    "TracingASGIMiddleware",
    "annotate",
    "clip_span",
    "configure_logging",
    "consume_span",
    "deidentify_prompt",
    "evaluate",
    "export_dashboards",
    "export_rules",
    "in_memory_telemetry",
    "inject",
    "job_trace",
    "log_context",
    "log_external_error",
    "plan_replay",
    "producer_span",
    "render_ascii",
    "render_markdown",
    "setup_telemetry",
    "stage_span",
    "start_job_trace",
    "to_dot",
    "to_json",
    "traced",
    "traced_handler",
    "undeclared_name_candidates",
    "validate_attributes",
    "validate_coverage",
    "validate_dashboards",
]
