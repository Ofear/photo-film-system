"""Alert definitions as code, plus an evaluator that can be simulated.

`docs/07 §3.1`: alert on the conditions that mean **the product is broken**, not on a number
that moved. Seven rules, each with a stated reason, most of them earned from a specific
failure in the reference project.

Two halves, deliberately separate:

* `ALERTS` — the definitions, as data. Exported to whatever backend is configured
  (`export_rules()` produces a Prometheus-shaped rule group), so the alert set is reviewable
  in a diff instead of in a vendor console where nobody can see it change.
* `evaluate` — the same conditions evaluated in-process against a `Signals` snapshot. This
  exists so an alert can be *tested*. An alerting config that has never fired is an untested
  code path, and the balance-floor rule in particular must work the first time it is needed:
  the reference project hit HTTP 402 three times mid-chain, and each one stranded the rest of
  the film.

`for_duration_s` is carried in the definition but not applied by `evaluate` — sustained-window
logic belongs to the backend, which has the time series. `evaluate` answers "is the condition
true in this snapshot", which is what a simulation can assert.
"""

from __future__ import annotations

from enum import StrEnum
from typing import TYPE_CHECKING, Any, Final

from pydantic import BaseModel, ConfigDict

if TYPE_CHECKING:  # pragma: no cover - typing only
    from collections.abc import Callable


class AlertSeverity(StrEnum):
    """Who gets woken up.

    `PAGE` is reserved for "the product is broken now, and it will stay broken until a human
    acts". Everything else is a ticket — an alert set where everything pages is an alert set
    nobody reads.
    """

    PAGE = "page"
    TICKET = "ticket"
    INFO = "info"


class Signals(BaseModel):
    """A snapshot of everything the alert set reads.

    One flat model rather than per-rule inputs, so `evaluate` can be called with whatever the
    collector managed to gather. Every field is optional with a benign default: a missing
    signal must not fire an alert, because a collector outage that pages on all seven rules at
    once trains people to ignore the alert channel.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    # -- queue / orchestration --------------------------------------------- #
    oldest_ready_step_age_s: float = 0.0
    media_queue_depth: int = 0
    media_worker_capacity: int = 1

    # -- provider ----------------------------------------------------------- #
    generations_1h: int = 0
    stalled_generations_1h: int = 0
    provider_requests_15m: int = 0
    provider_error_responses_15m: int = 0
    provider_balance_usd: float | None = None
    forecast_daily_spend_usd: float = 0.0

    # -- quality ------------------------------------------------------------ #
    first_pass_rate: float | None = None
    first_pass_rate_last_week: float | None = None

    # -- gates -------------------------------------------------------------- #
    oldest_awaiting_input_age_days: float = 0.0

    # -- derived ------------------------------------------------------------ #

    @property
    def stall_rate(self) -> float:
        if not self.generations_1h:
            return 0.0
        return self.stalled_generations_1h / self.generations_1h

    @property
    def provider_error_rate(self) -> float:
        if not self.provider_requests_15m:
            return 0.0
        return self.provider_error_responses_15m / self.provider_requests_15m

    @property
    def days_of_balance(self) -> float | None:
        """Balance expressed in days of forecast spend.

        `None` when the forecast is zero — a platform that is not spending cannot run out,
        and dividing by zero here would page on a quiet weekend.
        """
        if self.provider_balance_usd is None or self.forecast_daily_spend_usd <= 0:
            return None
        return self.provider_balance_usd / self.forecast_daily_spend_usd


class AlertRule(BaseModel):
    """One alert, as reviewable data."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    id: str
    title: str
    severity: AlertSeverity
    #: Human-readable condition, exactly as `docs/07 §3.1` states it.
    condition: str
    #: Why this is an alert and not a metric. If this is hard to write, it is not an alert.
    why: str
    #: Backend expression. Prometheus-flavoured because it is the most portable dialect; the
    #: metric names come from `metrics.M` so they are checked against what we actually emit.
    expr: str
    for_duration_s: int = 0
    runbook: str = ""
    dashboard: str = ""
    threshold: float | None = None


class AlertEvent(BaseModel):
    """A fired alert. Carries the observed value, because "queue starvation" without the age
    sends the responder straight back to a dashboard."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    rule_id: str
    severity: AlertSeverity
    message: str
    value: float | None = None
    threshold: float | None = None


# -- thresholds, named so a test asserts the same number the rule uses ------- #

QUEUE_STARVATION_AGE_S: Final = 15 * 60
STALL_RATE_LIMIT: Final = 0.10
PROVIDER_ERROR_RATE_LIMIT: Final = 0.05
BALANCE_FLOOR_DAYS: Final = 3.0
QC_COLLAPSE_DROP_PP: Final = 0.15
ENCODE_BACKLOG_FACTOR: Final = 2.0
STUCK_GATE_DAYS: Final = 7.0


ALERTS: Final[tuple[AlertRule, ...]] = (
    AlertRule(
        id="queue_starvation",
        title="Queue starvation",
        severity=AlertSeverity.PAGE,
        condition=f"oldest ready job_step age > {QUEUE_STARVATION_AGE_S // 60} min",
        why=(
            "Jobs silently not progressing. This one is invisible in RED metrics: error rate "
            "is zero and latency looks fine, because nothing is being attempted at all."
        ),
        expr=f"max(pfs_queue_oldest_ready_age_s) > {QUEUE_STARVATION_AGE_S}",
        for_duration_s=300,
        threshold=QUEUE_STARVATION_AGE_S,
        runbook="Check scheduler liveness, then depends_on cycles, then worker count.",
        dashboard="service-health",
    ),
    AlertRule(
        id="generation_stall_rate",
        title="Generation stall rate",
        severity=AlertSeverity.PAGE,
        condition=f"stalled/total > {STALL_RATE_LIMIT:.0%} over 1h",
        why=(
            "Provider degradation. Measured in the reference project: one task sat RUNNING "
            "for 47 minutes while its siblings finished in ~3."
        ),
        expr=(
            f"sum(rate(pfs_provider_stalls[1h])) / sum(rate(pfs_generations[1h])) "
            f"> {STALL_RATE_LIMIT}"
        ),
        for_duration_s=600,
        threshold=STALL_RATE_LIMIT,
        runbook="Compare per-model stall rates; route away from the degraded model.",
        dashboard="pipeline-quality",
    ),
    AlertRule(
        id="provider_error_spike",
        title="Provider error spike",
        severity=AlertSeverity.PAGE,
        condition=f"5xx or 402 rate > {PROVIDER_ERROR_RATE_LIMIT:.0%} over 15 min",
        why="Outage or balance exhausted. A 402 is not an error to retry — it is a stop.",
        expr=(
            f"sum(rate(pfs_provider_errors[15m])) / sum(rate(pfs_generations[15m])) "
            f"> {PROVIDER_ERROR_RATE_LIMIT}"
        ),
        for_duration_s=300,
        threshold=PROVIDER_ERROR_RATE_LIMIT,
        runbook="Check the full external error body in logs; 1008 means top up, not retry.",
        dashboard="service-health",
    ),
    AlertRule(
        id="balance_floor",
        title="Provider balance floor",
        severity=AlertSeverity.PAGE,
        condition=f"platform provider balance < {BALANCE_FLOOR_DAYS:.0f} days of forecast spend",
        why=(
            "A 402 mid-chain strands the rest of the film — it broke chains three times in "
            "the reference project. This alert must fire days before the wall, which is why "
            "it is denominated in forecast days and not in dollars."
        ),
        expr=(
            f"min(pfs_provider_balance_usd) / "
            f"avg_over_time(pfs_forecast_daily_spend_usd[7d]) < {BALANCE_FLOOR_DAYS}"
        ),
        threshold=BALANCE_FLOOR_DAYS,
        runbook="Top up the provider account. Do not resume paused jobs before it clears.",
        dashboard="cost-and-credits",
    ),
    AlertRule(
        id="qc_first_pass_collapse",
        title="QC first-pass collapse",
        severity=AlertSeverity.PAGE,
        condition=(
            f"first-attempt pass rate drops > {QC_COLLAPSE_DROP_PP * 100:.0f}pp "
            f"week-over-week"
        ),
        why=(
            "Model drift — the highest-severity silent failure in the system. Providers change "
            "models under a stable name, and without this you learn about it from user "
            "complaints while the retry factor eats the margin."
        ),
        expr=(
            "(avg_over_time(pfs_qc_first_attempt_pass[7d] offset 7d) - "
            f"avg_over_time(pfs_qc_first_attempt_pass[7d])) > {QC_COLLAPSE_DROP_PP}"
        ),
        threshold=QC_COLLAPSE_DROP_PP,
        runbook="Compare ledger metrics for identical prompt_hash across the two weeks.",
        dashboard="pipeline-quality",
    ),
    AlertRule(
        id="encode_backlog",
        title="Encode backlog",
        severity=AlertSeverity.TICKET,
        condition=(
            f"media queue depth > {ENCODE_BACKLOG_FACTOR:.0f}x worker capacity for 10 min"
        ),
        why="Deliveries about to be late. Still recoverable by scaling, so a ticket, not a page.",
        expr=(
            f'pfs_queue_depth{{queue_topic="media"}} / pfs_workers_count{{queue_topic="media"}} '
            f"> {ENCODE_BACKLOG_FACTOR}"
        ),
        for_duration_s=600,
        threshold=ENCODE_BACKLOG_FACTOR,
        runbook="Scale encode workers; check for a stuck ffmpeg process holding a slot.",
        dashboard="service-health",
    ),
    AlertRule(
        id="stuck_gates",
        title="Stuck human gates",
        severity=AlertSeverity.INFO,
        condition=f"jobs in awaiting_input > {STUCK_GATE_DAYS:.0f} days",
        why=(
            "A user-abandonment signal, not an error. Human gates are designed to sit "
            "indefinitely (`docs/03 §3`), so paging on this would be paging on the design."
        ),
        expr=f"max(pfs_job_awaiting_input_age_days) > {STUCK_GATE_DAYS}",
        threshold=STUCK_GATE_DAYS,
        runbook="Product follow-up, not ops. Feeds the Gate B drop-off funnel panel.",
        dashboard="product-funnel",
    ),
)

ALERTS_BY_ID: Final[dict[str, AlertRule]] = {rule.id: rule for rule in ALERTS}


def _fire(rule_id: str, message: str, value: float | None) -> AlertEvent:
    rule = ALERTS_BY_ID[rule_id]
    return AlertEvent(
        rule_id=rule.id,
        severity=rule.severity,
        message=message,
        value=value,
        threshold=rule.threshold,
    )


#: One predicate per rule, returning the `AlertEvent` or None. Kept as a table so
#: `test_alerts` can assert that every declared rule has an evaluator — an alert defined in
#: `ALERTS` but never evaluated would export to the backend and pass review while being
#: untested here.
def _queue_starvation(s: Signals) -> AlertEvent | None:
    if s.oldest_ready_step_age_s > QUEUE_STARVATION_AGE_S:
        return _fire(
            "queue_starvation",
            f"oldest ready step is {s.oldest_ready_step_age_s / 60:.1f} min old; "
            f"jobs are not progressing",
            s.oldest_ready_step_age_s,
        )
    return None


def _generation_stall_rate(s: Signals) -> AlertEvent | None:
    if s.generations_1h and s.stall_rate > STALL_RATE_LIMIT:
        return _fire(
            "generation_stall_rate",
            f"{s.stall_rate:.0%} of generations stalled in the last hour",
            s.stall_rate,
        )
    return None


def _provider_error_spike(s: Signals) -> AlertEvent | None:
    if s.provider_requests_15m and s.provider_error_rate > PROVIDER_ERROR_RATE_LIMIT:
        return _fire(
            "provider_error_spike",
            f"provider error rate {s.provider_error_rate:.0%} over 15 min",
            s.provider_error_rate,
        )
    return None


def _balance_floor(s: Signals) -> AlertEvent | None:
    days = s.days_of_balance
    if days is not None and days < BALANCE_FLOOR_DAYS:
        return _fire(
            "balance_floor",
            f"provider balance ${s.provider_balance_usd:,.0f} is {days:.1f} days of "
            f"forecast spend (floor {BALANCE_FLOOR_DAYS:.0f}d)",
            days,
        )
    return None


def _qc_first_pass_collapse(s: Signals) -> AlertEvent | None:
    if s.first_pass_rate is None or s.first_pass_rate_last_week is None:
        return None
    drop = s.first_pass_rate_last_week - s.first_pass_rate
    if drop > QC_COLLAPSE_DROP_PP:
        return _fire(
            "qc_first_pass_collapse",
            f"first-attempt pass rate fell {drop * 100:.1f}pp week-over-week "
            f"({s.first_pass_rate_last_week:.0%} → {s.first_pass_rate:.0%}); suspect drift",
            drop,
        )
    return None


def _encode_backlog(s: Signals) -> AlertEvent | None:
    capacity = max(s.media_worker_capacity, 1)
    ratio = s.media_queue_depth / capacity
    if ratio > ENCODE_BACKLOG_FACTOR:
        return _fire(
            "encode_backlog",
            f"media queue depth {s.media_queue_depth} is {ratio:.1f}x worker capacity",
            ratio,
        )
    return None


def _stuck_gates(s: Signals) -> AlertEvent | None:
    if s.oldest_awaiting_input_age_days > STUCK_GATE_DAYS:
        return _fire(
            "stuck_gates",
            f"a job has been awaiting input for {s.oldest_awaiting_input_age_days:.1f} days",
            s.oldest_awaiting_input_age_days,
        )
    return None


EVALUATORS: Final[dict[str, Callable[[Signals], AlertEvent | None]]] = {
    "queue_starvation": _queue_starvation,
    "generation_stall_rate": _generation_stall_rate,
    "provider_error_spike": _provider_error_spike,
    "balance_floor": _balance_floor,
    "qc_first_pass_collapse": _qc_first_pass_collapse,
    "encode_backlog": _encode_backlog,
    "stuck_gates": _stuck_gates,
}


def evaluate(signals: Signals, *, only: tuple[str, ...] | None = None) -> tuple[AlertEvent, ...]:
    """Every alert that is true for this snapshot, in declaration order.

    Declaration order, not severity order, so the output is stable across runs — a
    simulation that asserts on ordering should not become flaky because a dict changed.
    """
    selected = [r.id for r in ALERTS if only is None or r.id in only]
    events = []
    for rule_id in selected:
        event = EVALUATORS[rule_id](signals)
        if event is not None:
            events.append(event)
    return tuple(events)


def export_rules(*, group_name: str = "pfs") -> dict[str, Any]:
    """Prometheus-shaped rule group.

    Emitted as a plain dict so the deployment serialises it (YAML, JSON, Terraform) without
    this package taking a dependency on a serialiser or a vendor SDK.
    """
    return {
        "groups": [
            {
                "name": group_name,
                "rules": [
                    {
                        "alert": rule.id,
                        "expr": rule.expr,
                        "for": f"{rule.for_duration_s}s" if rule.for_duration_s else "0s",
                        "labels": {"severity": rule.severity.value},
                        "annotations": {
                            "summary": rule.title,
                            "condition": rule.condition,
                            "why": rule.why,
                            "runbook": rule.runbook,
                            "dashboard": rule.dashboard,
                        },
                    }
                    for rule in ALERTS
                ],
            }
        ]
    }


__all__ = [
    "ALERTS",
    "ALERTS_BY_ID",
    "BALANCE_FLOOR_DAYS",
    "ENCODE_BACKLOG_FACTOR",
    "EVALUATORS",
    "PROVIDER_ERROR_RATE_LIMIT",
    "QC_COLLAPSE_DROP_PP",
    "QUEUE_STARVATION_AGE_S",
    "STALL_RATE_LIMIT",
    "STUCK_GATE_DAYS",
    "AlertEvent",
    "AlertRule",
    "AlertSeverity",
    "Signals",
    "evaluate",
    "export_rules",
]
