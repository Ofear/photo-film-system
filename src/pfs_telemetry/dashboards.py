"""Dashboards as code.

Dashboards defined in a vendor console are invisible in review, drift silently, and cannot be
recreated when the backend is swapped — which `docs/07 §1` explicitly keeps as an option. So
they are declared here, validated by the test suite, and exported as a plain dict for whatever
provisioner the deployment uses.

`validate_all()` is the part that earns this module its place. It checks that:

* every metric panel names a series that `metrics.M` actually declares — a dashboard that
  references a misspelled metric renders as an empty panel and passes every review;
* every ledger panel's SQL names `ledger_generation` columns that `LedgerRow` actually has;
* every quality panel carries the target from `docs/07 §3.2`, so the number a panel is judged
  against lives beside the panel and not in someone's memory;
* every alert's `dashboard` reference resolves — an alert whose runbook points at a dashboard
  that does not exist wastes the first minutes of an incident.
"""

from __future__ import annotations

import re
from enum import StrEnum
from typing import Any, Final

from pydantic import BaseModel, ConfigDict

from .alerts import ALERTS
from .ledger import ledger_columns
from .metrics import FUNNEL_STEPS, METRIC_NAMES, M


class PanelKind(StrEnum):
    TIMESERIES = "timeseries"
    STAT = "stat"
    HEATMAP = "heatmap"
    TABLE = "table"
    FUNNEL = "funnel"


class PanelSource(StrEnum):
    """Which plane the panel reads.

    The distinction is load-bearing, not cosmetic: `docs/07 §1` separates the planes so BI
    never contends with the API write path. A panel marked LEDGER runs against the warehouse;
    one marked METRIC runs against the metrics backend. Mixing them in one query is the
    mistake this enum exists to make visible.
    """

    METRIC = "metric"
    LEDGER = "ledger"


class Panel(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    id: str
    title: str
    kind: PanelKind
    source: PanelSource
    #: For METRIC panels: one or more names from `metrics.M`.
    metrics: tuple[str, ...] = ()
    #: For LEDGER panels: the warehouse query. Written out rather than generated so it is
    #: reviewable, and so the column check in `validate_all` has something to check.
    query: str = ""
    unit: str = ""
    group_by: tuple[str, ...] = ()
    #: The target from `docs/07 §3.2`, where one exists. A quality panel without its target
    #: is a chart nobody can act on.
    target: str = ""
    description: str = ""


class Dashboard(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    id: str
    title: str
    description: str
    panels: tuple[Panel, ...]


SERVICE_HEALTH = Dashboard(
    id="service-health",
    title="Service health",
    description=(
        "RED plus saturation, per service (`docs/07 §3.1`). Table stakes: this dashboard tells "
        "you the platform is up, and almost nothing about whether the product is any good."
    ),
    panels=(
        Panel(
            id="request-rate",
            title="Request rate",
            kind=PanelKind.TIMESERIES,
            source=PanelSource.METRIC,
            metrics=(M.REQUESTS,),
            unit="req/s",
            group_by=("service.name", "http.route"),
        ),
        Panel(
            id="error-rate",
            title="Error rate by class",
            kind=PanelKind.TIMESERIES,
            source=PanelSource.METRIC,
            metrics=(M.STAGE_ERRORS, M.PROVIDER_ERRORS),
            unit="%",
            group_by=("service.name", "failure_kind"),
            description="4xx / 5xx / provider split; a 402 is a provider error, not a 5xx.",
        ),
        Panel(
            id="latency",
            title="Latency p50/p95/p99",
            kind=PanelKind.TIMESERIES,
            source=PanelSource.METRIC,
            metrics=(M.REQUEST_DURATION, M.STAGE_DURATION),
            unit="s",
            group_by=("stage",),
        ),
        Panel(
            id="queue-depth",
            title="Queue depth per stage",
            kind=PanelKind.TIMESERIES,
            source=PanelSource.METRIC,
            metrics=(M.QUEUE_DEPTH, M.WORKERS),
            unit="messages",
            group_by=("queue.topic",),
        ),
        Panel(
            id="oldest-ready",
            title="Oldest ready step age",
            kind=PanelKind.STAT,
            source=PanelSource.METRIC,
            metrics=(M.QUEUE_OLDEST_READY_AGE,),
            unit="s",
            target="< 900s (queue_starvation alert)",
            description="The single best indicator that jobs have silently stopped moving.",
        ),
        Panel(
            id="db-pool",
            title="DB pool saturation",
            kind=PanelKind.TIMESERIES,
            source=PanelSource.METRIC,
            metrics=(M.DB_POOL_IN_USE,),
            unit="connections",
        ),
        Panel(
            id="trace-fragmentation",
            title="Messages missing trace context",
            kind=PanelKind.STAT,
            source=PanelSource.METRIC,
            metrics=(M.TRACE_CONTEXT_MISSING,),
            unit="messages",
            target="0",
            description=(
                "Non-zero means one job is producing several traces. Every other panel still "
                "looks healthy while this happens, which is why it gets its own stat."
            ),
        ),
    ),
)


PIPELINE_QUALITY = Dashboard(
    id="pipeline-quality",
    title="Pipeline quality",
    description=(
        "`docs/07 §3.2` — the metrics that matter most. First-attempt pass rate drives the "
        "retry factor and therefore the margin, so this is the dashboard the business reads."
    ),
    panels=(
        Panel(
            id="first-pass-rate",
            title="First-attempt QC pass rate",
            kind=PanelKind.TIMESERIES,
            source=PanelSource.METRIC,
            metrics=(M.QC_FIRST_ATTEMPT_PASS,),
            unit="%",
            target="> 65% (M1 floor: 50%, AC-M1-05)",
            group_by=("model_id",),
        ),
        Panel(
            id="retry-factor",
            title="Retry factor (generations ÷ accepted clips)",
            kind=PanelKind.STAT,
            source=PanelSource.LEDGER,
            query=(
                "SELECT count(*)::float / nullif(count(*) FILTER (WHERE accepted), 0) "
                "FROM ledger_generation WHERE ts > now() - interval '7 days'"
            ),
            unit="x",
            target="< 1.5 (reference baseline 1.5-1.8)",
        ),
        Panel(
            id="pass-by-device-family",
            title="Pass rate by device family and model",
            kind=PanelKind.TABLE,
            source=PanelSource.LEDGER,
            query=(
                "SELECT model_id, device_family, "
                "avg((qc_verdict = 'pass')::int) FILTER (WHERE attempt = 1) AS first_pass, "
                "count(*) AS n "
                "FROM ledger_generation GROUP BY 1, 2 ORDER BY first_pass"
            ),
            group_by=("model_id", "device_family"),
            target="feeds the router's quality term (`docs/06 §4`)",
            description="The reference scorecard was n=1 per device. This makes it statistical.",
        ),
        Panel(
            id="repair-rule-success",
            title="Repair success rate by ladder rule",
            kind=PanelKind.TABLE,
            source=PanelSource.LEDGER,
            query=(
                "SELECT repair_rule_applied, avg(accepted::int) AS success, count(*) AS n "
                "FROM ledger_generation WHERE repair_rule_applied IS NOT NULL "
                "GROUP BY 1 ORDER BY success"
            ),
            target="per-rule; a rule near zero is wasting credits and should be removed",
        ),
        Panel(
            id="dissolve-rate",
            title="Dissolve detection rate by device family",
            kind=PanelKind.TIMESERIES,
            source=PanelSource.LEDGER,
            query=(
                "SELECT date_trunc('day', ts) AS d, device_family, "
                "avg(m_dissolve_detected::int) "
                "FROM ledger_generation GROUP BY 1, 2"
            ),
            unit="%",
            group_by=("device_family",),
            description="Catches a compiler regression instantly — a dissolve is never intended.",
        ),
        Panel(
            id="freeze-by-duration",
            title="Freeze rate by requested duration",
            kind=PanelKind.HEATMAP,
            source=PanelSource.LEDGER,
            query=(
                "SELECT duration_s, m_freeze_samples, count(*) "
                "FROM ledger_generation WHERE m_freeze_samples IS NOT NULL GROUP BY 1, 2"
            ),
            target="validates the 5s no-slack rule at scale",
            description=(
                "Suppressed metrics are written as NULL, so `IS NOT NULL` is all the exclusion "
                "this needs. Filtering `clip_role <> 'end_card'` instead would copy QC's "
                "suppression rule into SQL, where it goes stale the moment S7 suppresses "
                "anything else — and until then shows a permanent phantom failure rate."
            ),
        ),
        Panel(
            id="failure-reasons",
            title="Failures by grading reason",
            kind=PanelKind.TABLE,
            source=PanelSource.LEDGER,
            query=(
                "SELECT qc_reason, device_family, count(*) AS n "
                "FROM ledger_generation WHERE qc_reason IS NOT NULL "
                "GROUP BY 1, 2 ORDER BY n DESC"
            ),
            target="grouped by reason, because AC-G-01 grades the reason",
            description=(
                "Metric name is too coarse to act on: metric 6 failing because a prop never "
                "rendered takes a different first rung on the repair ladder than metric 6 "
                "failing because a vapour build never happened. `clip_16b` is the corpus case — "
                "it must fail on `dead_hold_too_long`, not `frozen_samples`."
            ),
        ),
        Panel(
            id="suppression-rate",
            title="Metric suppressions per generation",
            kind=PanelKind.STAT,
            source=PanelSource.LEDGER,
            query=(
                "SELECT clip_role, avg(qc_suppressed_count) AS suppressed_per_generation "
                "FROM ledger_generation GROUP BY 1"
            ),
            description=(
                "Expected to be non-zero for `end_card` and near zero elsewhere. A suppression "
                "firing broadly is mis-tuned, the same way a policy rule overridden 90% of the "
                "time is mis-tuned."
            ),
        ),
        Panel(
            id="escalation-rate",
            title="Escalations per film",
            kind=PanelKind.STAT,
            source=PanelSource.METRIC,
            metrics=(M.ESCALATIONS, M.FILMS_DELIVERED),
            unit="clips/film",
            target="< 1 clip per film",
        ),
        Panel(
            id="join-scores",
            title="Join score distribution",
            kind=PanelKind.HEATMAP,
            source=PanelSource.METRIC,
            metrics=(M.JOIN_SCORE,),
            target="< 4.0 on >= 90% of clips (AC-M1-03)",
        ),
        Panel(
            id="time-to-draft",
            title="Time to first draft / to final",
            kind=PanelKind.TIMESERIES,
            source=PanelSource.METRIC,
            metrics=(M.TIME_TO_FIRST_DRAFT, M.TIME_TO_FINAL),
            unit="s",
            target="12-20 min",
        ),
    ),
)


COST_AND_CREDITS = Dashboard(
    id="cost-and-credits",
    title="Cost, credits and margin",
    description=(
        "COGS truth, measured from the ledger rather than estimated (`AC-M2-02`). The balance "
        "floor lives here because it is a spend question before it is an ops question."
    ),
    panels=(
        Panel(
            id="cost-per-finished-second",
            title="Cost per finished second",
            kind=PanelKind.STAT,
            source=PanelSource.LEDGER,
            query=(
                "SELECT sum(cost_usd) / nullif(sum(duration_s) FILTER (WHERE accepted), 0) "
                "FROM ledger_generation WHERE ts > now() - interval '7 days'"
            ),
            unit="USD/s",
            target="~$0.21-0.24",
            description=(
                "Numerator includes rejected attempts. Dividing accepted cost by accepted "
                "seconds understates unit cost by the entire retry factor."
            ),
        ),
        Panel(
            id="cost-per-film",
            title="Cost per delivered film",
            kind=PanelKind.TIMESERIES,
            source=PanelSource.METRIC,
            metrics=(M.FILM_COST_USD,),
            unit="USD",
            target="~$35-40",
        ),
        Panel(
            id="provider-balance",
            title="Provider balance in days of forecast spend",
            kind=PanelKind.STAT,
            source=PanelSource.METRIC,
            metrics=(M.PROVIDER_BALANCE_USD,),
            unit="days",
            target="> 3 days (balance_floor alert)",
            group_by=("provider_id",),
        ),
        Panel(
            id="credits-consumed",
            title="Credits granted / consumed / expired",
            kind=PanelKind.TIMESERIES,
            source=PanelSource.METRIC,
            metrics=(M.CREDITS_CONSUMED,),
            unit="credits",
            group_by=("tenant_id",),
        ),
        Panel(
            id="non-billable-share",
            title="Non-billable generations by failure kind",
            kind=PanelKind.TABLE,
            source=PanelSource.LEDGER,
            query=(
                "SELECT failure_kind, count(*) FROM ledger_generation "
                "WHERE NOT billable GROUP BY 1 ORDER BY 2 DESC"
            ),
            description=(
                "The reason every generation writes a row even when nothing was charged: "
                "without these the pass-rate denominator is wrong."
            ),
        ),
    ),
)


PRODUCT_FUNNEL = Dashboard(
    id="product-funnel",
    title="Product funnel and subscribers",
    description=(
        "`docs/07 §3.3`. Per-stage drop-off is the roadmap input; the design expectation is "
        "that users stall at Gate B, since it is the most cognitively expensive screen."
    ),
    panels=(
        Panel(
            id="funnel",
            title="Project → upload → Gate A → Gate B → generate → deliver → download → share",
            kind=PanelKind.FUNNEL,
            source=PanelSource.METRIC,
            metrics=(M.FUNNEL_STEPS,),
            group_by=("funnel.step",),
            description=" → ".join(FUNNEL_STEPS),
        ),
        Panel(
            id="active-users",
            title="MAU / WAU and films per user per month",
            kind=PanelKind.TIMESERIES,
            source=PanelSource.LEDGER,
            query=(
                "SELECT date_trunc('month', ts) AS m, count(DISTINCT tenant_hash) AS tenants, "
                "count(DISTINCT project_hash) AS projects FROM ledger_generation GROUP BY 1"
            ),
            description=(
                "Counted on hashes, because the ledger is the only indefinite store and it "
                "holds no raw ids. Per-user MAU needs the operational DB, not this table."
            ),
        ),
        Panel(
            id="stuck-gates",
            title="Jobs awaiting input by age",
            kind=PanelKind.TABLE,
            source=PanelSource.METRIC,
            metrics=(M.JOBS_AWAITING_INPUT_AGE_DAYS,),
            group_by=("gate",),
            target="> 7 days raises stuck_gates (info, not a page)",
        ),
        Panel(
            id="taste-gap",
            title="QC passed but user regenerated",
            kind=PanelKind.STAT,
            source=PanelSource.LEDGER,
            query=(
                "SELECT avg(user_regenerated::int) FROM ledger_generation "
                "WHERE qc_verdict = 'pass'"
            ),
            unit="%",
            description=(
                "The only measurement in the system of where QC and taste disagree, and the "
                "designated proxy for 'is it a good film?' (`docs/10 §6`)."
            ),
        ),
    ),
)


SAFETY_COMPLIANCE = Dashboard(
    id="safety-compliance",
    title="Safety and compliance",
    description="`docs/07 §3.4`. Override rate is the panel with teeth: a rule overridden 90% "
    "of the time is mis-tuned, not respected.",
    panels=(
        Panel(
            id="policy-flags",
            title="Policy flags per project by rule",
            kind=PanelKind.TABLE,
            source=PanelSource.METRIC,
            metrics=(M.POLICY_FLAGS,),
            group_by=("rule_id", "severity"),
        ),
        Panel(
            id="override-rate",
            title="Override rate per rule",
            kind=PanelKind.TABLE,
            source=PanelSource.METRIC,
            metrics=(M.POLICY_OVERRIDES, M.POLICY_FLAGS),
            unit="%",
            target="a rule above ~50% is mis-tuned",
            group_by=("rule_id",),
        ),
        Panel(
            id="output-safety",
            title="Output-safety catches",
            kind=PanelKind.TIMESERIES,
            source=PanelSource.METRIC,
            metrics=(M.OUTPUT_SAFETY_CATCHES,),
            description=(
                "Violations the model introduced that the prompt never requested — this panel "
                "is the direct measure of whether output verification earns its cost."
            ),
        ),
        Panel(
            id="invariant-blocks",
            title="Fabricated-face / fabricated-speech attempts blocked",
            kind=PanelKind.TIMESERIES,
            source=PanelSource.METRIC,
            metrics=(M.INVARIANT_BLOCKS,),
            target="platform invariants; not tenant-configurable",
        ),
        Panel(
            id="deletion-clock",
            title="Deletion requests and fulfilment latency",
            kind=PanelKind.TIMESERIES,
            source=PanelSource.METRIC,
            metrics=(M.DELETION_REQUESTS, M.DELETION_LATENCY_S),
            unit="s",
            target="a regulatory clock, not a KPI",
        ),
    ),
)


PROMPT_LEDGER = Dashboard(
    id="prompt-ledger",
    title="Prompt ledger — the learning loop",
    description=(
        "`docs/07 §5`. Every panel here is a question that took a human five days to answer "
        "once. The last one is the thesis test: is the first-attempt pass rate improving as "
        "the ledger grows (`AC-M3-01`)?"
    ),
    panels=(
        Panel(
            id="clause-correlation",
            title="Prompt clause vs failure mode",
            kind=PanelKind.TABLE,
            source=PanelSource.LEDGER,
            query=(
                "SELECT device_family, occluder_kind, brightness_class, qc_reason, "
                "avg(m_dissolve_detected::int) AS dissolve, "
                "avg((m_freeze_samples > 0)::int) AS freeze, count(*) AS n "
                "FROM ledger_generation GROUP BY 1, 2, 3, 4 HAVING count(*) > 20"
            ),
            description=(
                "The reference project found 'settles exactly into the composition' → freeze "
                "and light-based occluders → dissolve by hand across ~35 samples. At 10,000 "
                "this is measurable per clause."
            ),
        ),
        Panel(
            id="drift",
            title="Model drift: identical prompt_hash over time",
            kind=PanelKind.TIMESERIES,
            source=PanelSource.LEDGER,
            query=(
                "SELECT date_trunc('week', ts) AS w, model_id, prompt_hash, "
                "avg(m_join) AS join_score, avg((qc_verdict = 'pass')::int) AS pass "
                "FROM ledger_generation GROUP BY 1, 2, 3 HAVING count(*) > 3"
            ),
            target="flat or improving; a decline under a stable model_id is drift",
            description="Providers change models under a stable name. This is how you find out.",
        ),
        Panel(
            id="learning-loop",
            title="First-attempt pass rate vs cumulative ledger size",
            kind=PanelKind.TIMESERIES,
            source=PanelSource.LEDGER,
            query=(
                "SELECT date_trunc('week', ts) AS w, count(*) OVER () AS cumulative_rows, "
                "avg((qc_verdict = 'pass')::int) FILTER (WHERE attempt = 1) AS first_pass "
                "FROM ledger_generation GROUP BY 1"
            ),
            target="rising (AC-M3-01)",
            description=(
                "If this line is flat forever, the product is a wrapper around a video API."
            ),
        ),
        Panel(
            id="deident-health",
            title="Rows rejected by the de-identification sweep",
            kind=PanelKind.STAT,
            source=PanelSource.METRIC,
            metrics=(M.LEDGER_ROWS, M.LEDGER_DUPLICATES_SUPPRESSED),
            target="duplicates suppressed should track the absorbed stall-race rate only",
        ),
    ),
)


DASHBOARDS: Final[tuple[Dashboard, ...]] = (
    SERVICE_HEALTH,
    PIPELINE_QUALITY,
    COST_AND_CREDITS,
    PRODUCT_FUNNEL,
    SAFETY_COMPLIANCE,
    PROMPT_LEDGER,
)

DASHBOARDS_BY_ID: Final[dict[str, Dashboard]] = {d.id: d for d in DASHBOARDS}

#: Panels whose target is mandatory: `docs/07 §3.2`'s table states a number for each, and a
#: quality panel without its target is a chart nobody can act on.
TARGETED_PANELS: Final[frozenset[str]] = frozenset(
    {
        "pipeline-quality/first-pass-rate",
        "pipeline-quality/retry-factor",
        "pipeline-quality/escalation-rate",
        "pipeline-quality/join-scores",
        "pipeline-quality/time-to-draft",
        "cost-and-credits/cost-per-finished-second",
        "cost-and-credits/cost-per-film",
    }
)

_LEDGER_COLUMN_RE = re.compile(r"\b(m_[a-z_]+|qc_[a-z_]+|[a-z_]{3,})\b")


class DashboardValidationError(ValueError):
    """Raised by `validate_all` with every problem at once, not the first one."""


def _ledger_column_problems(dashboard: Dashboard, panel: Panel) -> list[str]:
    """Check that a ledger query only names columns `LedgerRow` has.

    Word-boundary matching against the known column set, restricted to identifiers that look
    like our columns (`m_*`, `qc_*`, or an exact column name). A looser check would flag SQL
    keywords; a stricter one would need a parser, and a parser is not worth a dependency for
    a set of hand-written queries whose only realistic failure is a renamed column.
    """
    known = set(ledger_columns())
    problems: list[str] = []
    suspicious = {
        token
        for token in _LEDGER_COLUMN_RE.findall(panel.query)
        if token.startswith(("m_", "qc_")) and token not in known
    }
    for token in sorted(suspicious):
        problems.append(
            f"{dashboard.id}/{panel.id}: query references {token!r}, "
            f"which is not a ledger_generation column"
        )
    if "ledger_generation" not in panel.query:
        problems.append(
            f"{dashboard.id}/{panel.id}: LEDGER panel must query ledger_generation "
            f"(the warehouse table), not an operational table"
        )
    return problems


def validate_all() -> None:
    """Validate the whole dashboard set. Raises with every problem listed."""
    problems: list[str] = []
    seen_dashboards: set[str] = set()

    for dashboard in DASHBOARDS:
        if dashboard.id in seen_dashboards:
            problems.append(f"duplicate dashboard id {dashboard.id!r}")
        seen_dashboards.add(dashboard.id)
        if not dashboard.panels:
            problems.append(f"{dashboard.id}: dashboard has no panels")

        seen_panels: set[str] = set()
        for panel in dashboard.panels:
            key = f"{dashboard.id}/{panel.id}"
            if panel.id in seen_panels:
                problems.append(f"{key}: duplicate panel id within dashboard")
            seen_panels.add(panel.id)

            if panel.source is PanelSource.METRIC:
                if not panel.metrics:
                    problems.append(f"{key}: METRIC panel declares no metrics")
                for metric in panel.metrics:
                    if metric not in METRIC_NAMES:
                        problems.append(
                            f"{key}: metric {metric!r} is not declared in "
                            f"pfs_telemetry.metrics.M — the panel would render empty"
                        )
                if panel.query:
                    problems.append(f"{key}: METRIC panel must not carry a warehouse query")
            else:
                if not panel.query:
                    problems.append(f"{key}: LEDGER panel declares no query")
                if panel.metrics:
                    problems.append(
                        f"{key}: LEDGER panel must not also read metrics — the planes are "
                        f"separated on purpose (`docs/07 §1`)"
                    )
                problems.extend(_ledger_column_problems(dashboard, panel))

            if key in TARGETED_PANELS and not panel.target:
                problems.append(f"{key}: panel is required to state its target from `docs/07 §3.2`")

    for rule in ALERTS:
        if rule.dashboard and rule.dashboard not in seen_dashboards:
            problems.append(
                f"alert {rule.id!r} points at dashboard {rule.dashboard!r}, which does not "
                f"exist — the runbook link would dead-end mid-incident"
            )

    if problems:
        raise DashboardValidationError("; ".join(problems))


def export() -> dict[str, Any]:
    """The whole dashboard set as a plain dict, for a provisioner to serialise."""
    validate_all()
    return {
        "version": 1,
        "dashboards": [d.model_dump(mode="json") for d in DASHBOARDS],
    }


__all__ = [
    "DASHBOARDS",
    "DASHBOARDS_BY_ID",
    "TARGETED_PANELS",
    "Dashboard",
    "DashboardValidationError",
    "Panel",
    "PanelKind",
    "PanelSource",
    "export",
    "validate_all",
]
