"""Coverage of the user's monitoring requirement, checked against what actually exists.

The requirement, verbatim: *"monitor everything, usage, errors, users, servers, stability,
credits, subscribers, prompts, workflows, bi"*.

Ten items. This module states, per item, what covers it and what does not — and it is code
rather than prose so the claims are *checked*: every dashboard, alert and metric named as
evidence must exist, or `validate_coverage()` fails. A coverage report that drifts from the
code is worse than no report, because it is believed.

`PARTIAL` is used honestly and often. Several items are only half-coverable from inside this
package: `servers` needs an infrastructure collector nobody has deployed yet, and `subscribers`
needs billing events that S9 owns and has not defined. Claiming those as covered because a
dashboard panel exists would be exactly the "measure, don't eyeball" failure `CLAUDE.md` warns
about.
"""

from __future__ import annotations

from enum import StrEnum
from typing import Final

from pydantic import BaseModel, ConfigDict

from .alerts import ALERTS_BY_ID
from .dashboards import DASHBOARDS_BY_ID
from .ledger import ledger_columns
from .metrics import METRIC_NAMES


class CoverageStatus(StrEnum):
    COVERED = "covered"
    PARTIAL = "partial"
    NOT_COVERED = "not_covered"


class CoverageItem(BaseModel):
    """One word from the user's list, and the truth about it."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    requirement: str
    status: CoverageStatus
    #: What it means here — the user's word expanded into something measurable.
    interpretation: str
    dashboards: tuple[str, ...] = ()
    alerts: tuple[str, ...] = ()
    metrics: tuple[str, ...] = ()
    ledger_fields: tuple[str, ...] = ()
    modules: tuple[str, ...] = ()
    #: What is missing, and who owns it. Empty only when the item is genuinely complete.
    gap: str = ""
    owner_of_gap: str = ""


COVERAGE: Final[tuple[CoverageItem, ...]] = (
    CoverageItem(
        requirement="usage",
        status=CoverageStatus.COVERED,
        interpretation=(
            "Request and generation volume per tenant, films delivered, funnel step counts, "
            "generated seconds by model and resolution."
        ),
        dashboards=("service-health", "product-funnel"),
        metrics=("pfs.requests", "pfs.generations", "pfs.films.delivered", "pfs.funnel.steps"),
        ledger_fields=("duration_s", "resolution", "model_id", "attempt"),
        modules=("metrics", "middleware", "ledger"),
    ),
    CoverageItem(
        requirement="errors",
        status=CoverageStatus.COVERED,
        interpretation=(
            "Error rate by class (4xx / 5xx / provider), `failure_kind` on every failed span "
            "and every non-billable ledger row, and the full untruncated provider error body "
            "in logs."
        ),
        dashboards=("service-health",),
        alerts=("provider_error_spike",),
        metrics=("pfs.stage.errors", "pfs.provider.errors"),
        ledger_fields=("failure_kind", "billable"),
        modules=("spans", "logs", "middleware"),
    ),
    CoverageItem(
        requirement="users",
        status=CoverageStatus.PARTIAL,
        interpretation=(
            "Funnel drop-off per stage, per-tenant activity, stuck human gates, and the "
            "regeneration rate that shows where users disagree with QC."
        ),
        dashboards=("product-funnel",),
        alerts=("stuck_gates",),
        metrics=("pfs.funnel.steps", "pfs.job.awaiting_input_age_days"),
        ledger_fields=("tenant_hash", "project_hash", "user_regenerated"),
        modules=("metrics", "ledger"),
        gap=(
            "No per-user identity anywhere in the telemetry or ledger planes, by design: the "
            "ledger holds only salted tenant/project hashes because it is retained "
            "indefinitely. True MAU/WAU and per-user cohorts must be computed in the "
            "operational database, where `user` and `session` live."
        ),
        owner_of_gap="S9 (api) — users/sessions; ELT to the warehouse is M2",
    ),
    CoverageItem(
        requirement="servers",
        status=CoverageStatus.PARTIAL,
        interpretation=(
            "Worker count, queue depth, oldest-unacked age, DB pool saturation and the "
            "per-stage latency that saturation shows up in first."
        ),
        dashboards=("service-health",),
        alerts=("encode_backlog", "queue_starvation"),
        metrics=(
            "pfs.workers.count",
            "pfs.queue.depth",
            "pfs.queue.oldest_ready_age_s",
            "pfs.db.pool_in_use",
        ),
        modules=("metrics", "propagation"),
        gap=(
            "Host-level CPU, memory, disk and network are not emitted by application code and "
            "should not be: they come from the platform's own collector (node exporter, cloud "
            "monitoring agent, or the container runtime). The panels reference them; nothing "
            "in this repo produces them, so the dashboard is incomplete until a collector is "
            "deployed."
        ),
        owner_of_gap="deployment / infra — not a section in `docs/08 §2`",
    ),
    CoverageItem(
        requirement="stability",
        status=CoverageStatus.COVERED,
        interpretation=(
            "Stall rate, queue starvation, retry factor, first-attempt pass rate and its "
            "week-over-week collapse, plus trace-fragmentation as a meta-check that the "
            "monitoring itself is intact."
        ),
        dashboards=("service-health", "pipeline-quality"),
        alerts=("generation_stall_rate", "queue_starvation", "qc_first_pass_collapse"),
        metrics=(
            "pfs.provider.stalls",
            "pfs.qc.first_attempt_pass",
            "pfs.trace.context_missing",
        ),
        ledger_fields=("attempt", "qc_verdict", "accepted"),
        modules=("alerts", "ledger", "propagation"),
    ),
    CoverageItem(
        requirement="credits",
        status=CoverageStatus.PARTIAL,
        interpretation=(
            "Credits consumed per generation, provider balance measured in days of forecast "
            "spend, cost per finished second and per film, and the non-billable share by "
            "failure kind."
        ),
        dashboards=("cost-and-credits",),
        alerts=("balance_floor",),
        metrics=("pfs.credits.consumed", "pfs.provider.balance_usd"),
        ledger_fields=("cost_usd", "credits_consumed", "billable"),
        modules=("metrics", "alerts", "ledger"),
        gap=(
            "Only the *consume* side is instrumented here. Grants, subscription top-ups, "
            "reservations, releases, expiries and adjustments live in `credit_ledger` "
            "(`docs/03 §1`) and need an emitter on that table before "
            "granted/consumed/expired can be shown together. Open reservations — the number "
            "that determines whether a tenant can start a film — are not observable from this "
            "package at all."
        ),
        owner_of_gap="S9 (api) — owns credit_ledger and credit_reservation",
    ),
    CoverageItem(
        requirement="subscribers",
        status=CoverageStatus.NOT_COVERED,
        interpretation=(
            "Subscription MRR, ARPU, churn and reactivation, plan-tier distribution, "
            "credit-pack attach rate, films per subscriber per month, gross margin per plan "
            "tier."
        ),
        dashboards=(),
        metrics=(),
        modules=(),
        gap=(
            "No subscription or revenue events exist to instrument. The ledger deliberately "
            "cannot answer this: it is de-identified and holds no plan, price or subscription "
            "state. Margin per tier needs retail price joined to ledger COGS, and the retail "
            "side is not in this plane. Defined as a `docs/07 §3.3` requirement; deliverable "
            "at M2 with the warehouse ELT, not before."
        ),
        owner_of_gap="S9 (api) — subscriptions/billing; warehouse star schema is M3",
    ),
    CoverageItem(
        requirement="prompts",
        status=CoverageStatus.COVERED,
        interpretation=(
            "One de-identified `ledger_generation` row per generation with the prompt text, "
            "its hash, the creative shape that produced it, every QC measurement and the "
            "outcome — the compounding asset. Plus drift detection on identical prompt hashes, "
            "per-clause correlation against failure modes, and a hash join from each row back "
            "to the exact `ModelPayload` that produced it. Two scrubbing layers: an exact "
            "allow-list, and an undeclared-name heuristic that refuses the write."
        ),
        dashboards=("prompt-ledger",),
        metrics=("pfs.ledger.rows", "pfs.ledger.duplicates_suppressed"),
        ledger_fields=(
            "prompt_text",
            "prompt_hash",
            "prompt_token_count",
            "repair_rule_applied",
            "payload_prompt_sha256",
            "payload_body_sha256",
        ),
        modules=("ledger", "deidentify"),
    ),
    CoverageItem(
        requirement="workflows",
        status=CoverageStatus.COVERED,
        interpretation=(
            "One trace per job across every stage including queue hops, plus the operator step "
            "DAG with per-step status, attempt, input hash, duration and error, per-clip "
            "drill-down, audited actions and a replay plan."
        ),
        dashboards=("service-health",),
        alerts=("queue_starvation",),
        metrics=("pfs.stage.duration_s", "pfs.trace.context_missing"),
        modules=("propagation", "spans", "operator", "middleware"),
    ),
    CoverageItem(
        requirement="bi",
        status=CoverageStatus.PARTIAL,
        interpretation=(
            "The operational and strategic questions in `docs/07 §6`: real cost per film and "
            "per second, retry factor week over week, which device family costs most in "
            "retries, pass rate by model and device family, and whether first-attempt pass "
            "rate is improving as the ledger grows."
        ),
        dashboards=("prompt-ledger", "cost-and-credits", "pipeline-quality"),
        ledger_fields=("model_id", "device_family", "cost_usd", "accepted", "qc_verdict"),
        modules=("ledger", "dashboards"),
        gap=(
            "Every BI query defined here reads `ledger_generation` directly. There is no ELT, "
            "no star schema and no warehouse — `docs/07 §7` puts those at M2/M3 on purpose "
            "(\"don't build a data platform before there's a product\"). Product-side and "
            "revenue-side questions therefore cannot be answered yet; the cost, quality and "
            "prompt questions can."
        ),
        owner_of_gap="M2 ELT / M3 star schema — sequencing decision, not a missing section",
    ),
)


#: The user's list, in the order they said it. Used to prove nothing was quietly dropped.
REQUIREMENT_WORDS: Final[tuple[str, ...]] = (
    "usage",
    "errors",
    "users",
    "servers",
    "stability",
    "credits",
    "subscribers",
    "prompts",
    "workflows",
    "bi",
)


class CoverageValidationError(ValueError):
    """The report claims something that does not exist, or omits a requirement."""


def validate_coverage() -> None:
    """Check every claim in `COVERAGE` against the code. Raises with all problems at once."""
    problems: list[str] = []

    covered_words = tuple(item.requirement for item in COVERAGE)
    if covered_words != REQUIREMENT_WORDS:
        problems.append(
            f"coverage does not match the user's list in order: "
            f"expected {list(REQUIREMENT_WORDS)}, got {list(covered_words)}"
        )

    known_columns = set(ledger_columns())
    for item in COVERAGE:
        for dashboard_id in item.dashboards:
            if dashboard_id not in DASHBOARDS_BY_ID:
                problems.append(f"{item.requirement}: unknown dashboard {dashboard_id!r}")
        for alert_id in item.alerts:
            if alert_id not in ALERTS_BY_ID:
                problems.append(f"{item.requirement}: unknown alert {alert_id!r}")
        for metric in item.metrics:
            if metric not in METRIC_NAMES:
                problems.append(f"{item.requirement}: unknown metric {metric!r}")
        for field in item.ledger_fields:
            if field not in known_columns:
                problems.append(f"{item.requirement}: unknown ledger column {field!r}")
        if item.status is not CoverageStatus.COVERED and not item.gap:
            problems.append(
                f"{item.requirement}: status is {item.status.value} but no gap is stated — "
                f"an unexplained partial is a claim, not a finding"
            )
        if item.status is CoverageStatus.COVERED and item.gap:
            problems.append(
                f"{item.requirement}: claims COVERED while stating a gap; pick one"
            )
        if item.gap and not item.owner_of_gap:
            problems.append(f"{item.requirement}: gap has no owner")

    if problems:
        raise CoverageValidationError("; ".join(problems))


def coverage_by_status() -> dict[str, tuple[str, ...]]:
    buckets: dict[str, list[str]] = {status.value: [] for status in CoverageStatus}
    for item in COVERAGE:
        buckets[item.status.value].append(item.requirement)
    return {status: tuple(words) for status, words in buckets.items()}


_STATUS_LABEL: Final[dict[CoverageStatus, str]] = {
    CoverageStatus.COVERED: "covered",
    CoverageStatus.PARTIAL: "partial",
    CoverageStatus.NOT_COVERED: "not covered",
}


def render_markdown() -> str:
    """The report, generated from the validated data.

    Generated rather than hand-written so it cannot drift from the code it describes; the test
    suite compares it against the committed file and fails if they diverge.
    """
    validate_coverage()
    buckets = coverage_by_status()
    lines = [
        "# S12 — monitoring coverage against the stated requirement",
        "",
        "> Requirement, verbatim: *\"monitor everything, usage, errors, users, servers, "
        "stability, credits, subscribers, prompts, workflows, bi\"*",
        "",
        "**Generated from `pfs_telemetry/coverage.py`. Do not edit by hand** — every dashboard, "
        "alert, metric and ledger column named below is checked to exist by "
        "`validate_coverage()`, and `tests/telemetry/test_coverage.py` fails if this file and "
        "the code disagree.",
        "",
        f"- covered: {len(buckets['covered'])}/10 — {', '.join(buckets['covered'])}",
        f"- partial: {len(buckets['partial'])}/10 — {', '.join(buckets['partial'])}",
        f"- not covered: {len(buckets['not_covered'])}/10 — "
        f"{', '.join(buckets['not_covered']) or 'none'}",
        "",
        "| Requirement | Status | Covered by | Gap |",
        "|---|---|---|---|",
    ]
    for item in COVERAGE:
        evidence: list[str] = []
        if item.dashboards:
            evidence.append("dashboards: " + ", ".join(f"`{d}`" for d in item.dashboards))
        if item.alerts:
            evidence.append("alerts: " + ", ".join(f"`{a}`" for a in item.alerts))
        if item.modules:
            evidence.append("modules: " + ", ".join(f"`{m}`" for m in item.modules))
        lines.append(
            f"| **{item.requirement}** | {_STATUS_LABEL[item.status]} | "
            f"{'; '.join(evidence) or '—'} | {item.gap or '—'} |"
        )

    lines += ["", "## Detail", ""]
    for item in COVERAGE:
        lines += [
            f"### {item.requirement} — {_STATUS_LABEL[item.status]}",
            "",
            item.interpretation,
            "",
        ]
        if item.metrics:
            lines += ["Metrics: " + ", ".join(f"`{m}`" for m in item.metrics), ""]
        if item.ledger_fields:
            lines += [
                "Ledger columns: " + ", ".join(f"`{f}`" for f in item.ledger_fields),
                "",
            ]
        if item.gap:
            lines += [f"**Gap:** {item.gap}", "", f"**Owner:** {item.owner_of_gap}", ""]
    return "\n".join(lines).rstrip() + "\n"


__all__ = [
    "COVERAGE",
    "REQUIREMENT_WORDS",
    "CoverageItem",
    "CoverageStatus",
    "CoverageValidationError",
    "coverage_by_status",
    "render_markdown",
    "validate_coverage",
]
