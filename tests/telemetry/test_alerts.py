"""Alerts, exercised one rule at a time.

An alerting config that has never fired is an untested code path. Each rule gets a firing case
and a quiet case, because a predicate that always returns an event passes the first kind of test
and pages continuously in production.
"""

from __future__ import annotations

import pytest

from pfs_telemetry.alerts import (
    ALERTS,
    ALERTS_BY_ID,
    BALANCE_FLOOR_DAYS,
    ENCODE_BACKLOG_FACTOR,
    EVALUATORS,
    PROVIDER_ERROR_RATE_LIMIT,
    QC_COLLAPSE_DROP_PP,
    QUEUE_STARVATION_AGE_S,
    STALL_RATE_LIMIT,
    STUCK_GATE_DAYS,
    AlertSeverity,
    Signals,
    evaluate,
    export_rules,
)


def test_the_seven_documented_alerts_all_exist() -> None:
    """`docs/07 §3.1`. The table lists exactly these."""
    assert {rule.id for rule in ALERTS} == {
        "queue_starvation",
        "generation_stall_rate",
        "provider_error_spike",
        "balance_floor",
        "qc_first_pass_collapse",
        "encode_backlog",
        "stuck_gates",
    }


def test_every_rule_has_an_evaluator() -> None:
    """A rule in `ALERTS` with no evaluator exports to the backend and passes review while
    being untested here."""
    assert set(EVALUATORS) == {rule.id for rule in ALERTS}


def test_every_rule_explains_why_it_is_an_alert() -> None:
    for rule in ALERTS:
        assert rule.why, f"{rule.id} has no stated reason"
        assert rule.condition
        assert rule.expr
        assert rule.runbook, f"{rule.id} has no runbook"


def test_only_product_breaking_conditions_page() -> None:
    """An alert set where everything pages is an alert set nobody reads."""
    paging = {r.id for r in ALERTS if r.severity is AlertSeverity.PAGE}
    assert "stuck_gates" not in paging  # designed behaviour, not an error
    assert "encode_backlog" not in paging  # recoverable by scaling
    assert "balance_floor" in paging


# -- derived signals ----------------------------------------------------------- #


def test_derived_rates_are_zero_on_an_empty_window() -> None:
    empty = Signals()
    assert empty.stall_rate == 0.0
    assert empty.provider_error_rate == 0.0
    assert empty.days_of_balance is None


def test_days_of_balance_is_none_without_a_forecast() -> None:
    """A platform that is not spending cannot run out, and dividing by zero here would page on a
    quiet weekend."""
    assert Signals(provider_balance_usd=10.0, forecast_daily_spend_usd=0.0).days_of_balance is None


def test_days_of_balance_converts_dollars_to_runway() -> None:
    signals = Signals(provider_balance_usd=70.0, forecast_daily_spend_usd=35.0)
    assert signals.days_of_balance == 2.0


def test_a_missing_signal_never_fires() -> None:
    """A collector outage that pages on all seven rules trains people to ignore the channel."""
    assert evaluate(Signals()) == ()


# -- one firing case and one quiet case per rule ------------------------------- #


def test_queue_starvation_fires_past_fifteen_minutes() -> None:
    fired = evaluate(Signals(oldest_ready_step_age_s=QUEUE_STARVATION_AGE_S + 1))
    assert [e.rule_id for e in fired] == ["queue_starvation"]
    assert "min old" in fired[0].message
    assert fired[0].value == QUEUE_STARVATION_AGE_S + 1
    assert evaluate(Signals(oldest_ready_step_age_s=QUEUE_STARVATION_AGE_S)) == ()


def test_generation_stall_rate_fires_above_ten_percent() -> None:
    fired = evaluate(Signals(generations_1h=100, stalled_generations_1h=11))
    assert [e.rule_id for e in fired] == ["generation_stall_rate"]
    assert evaluate(Signals(generations_1h=100, stalled_generations_1h=10)) == ()


def test_stall_rate_does_not_fire_on_a_single_stalled_generation() -> None:
    """Guard against a rate computed from a denominator of one, where the first stall is 100%."""
    assert evaluate(Signals(generations_1h=0, stalled_generations_1h=1)) == ()


def test_provider_error_spike_fires_above_five_percent() -> None:
    fired = evaluate(Signals(provider_requests_15m=100, provider_error_responses_15m=6))
    assert [e.rule_id for e in fired] == ["provider_error_spike"]
    assert fired[0].threshold == PROVIDER_ERROR_RATE_LIMIT
    assert evaluate(Signals(provider_requests_15m=100, provider_error_responses_15m=5)) == ()


def test_balance_floor_fires_below_three_days_of_forecast_spend() -> None:
    """The reference project hit HTTP 402 three times mid-chain; each one stranded the rest of
    the film. This must fire days before the wall, not at it."""
    fired = evaluate(Signals(provider_balance_usd=70.0, forecast_daily_spend_usd=35.0))
    assert [e.rule_id for e in fired] == ["balance_floor"]
    assert fired[0].value == 2.0
    assert fired[0].threshold == BALANCE_FLOOR_DAYS
    assert "days of" in fired[0].message
    assert evaluate(Signals(provider_balance_usd=140.0, forecast_daily_spend_usd=35.0)) == ()


def test_balance_floor_does_not_fire_on_a_healthy_balance() -> None:
    assert evaluate(Signals(provider_balance_usd=5000.0, forecast_daily_spend_usd=35.0)) == ()


def test_qc_collapse_fires_on_a_fifteen_point_week_over_week_drop() -> None:
    fired = evaluate(Signals(first_pass_rate=0.50, first_pass_rate_last_week=0.70))
    assert [e.rule_id for e in fired] == ["qc_first_pass_collapse"]
    assert "drift" in fired[0].message
    assert evaluate(Signals(first_pass_rate=0.60, first_pass_rate_last_week=0.70)) == ()


def test_qc_collapse_needs_both_weeks() -> None:
    assert evaluate(Signals(first_pass_rate=0.10)) == ()
    assert evaluate(Signals(first_pass_rate_last_week=0.90)) == ()


def test_qc_collapse_ignores_an_improvement() -> None:
    assert evaluate(Signals(first_pass_rate=0.85, first_pass_rate_last_week=0.60)) == ()


def test_encode_backlog_fires_above_twice_worker_capacity() -> None:
    fired = evaluate(Signals(media_queue_depth=9, media_worker_capacity=4))
    assert [e.rule_id for e in fired] == ["encode_backlog"]
    assert fired[0].threshold == ENCODE_BACKLOG_FACTOR
    assert evaluate(Signals(media_queue_depth=8, media_worker_capacity=4)) == ()


def test_encode_backlog_survives_zero_reported_workers() -> None:
    """Reporting zero workers is itself a problem, but it must not divide by zero."""
    fired = evaluate(Signals(media_queue_depth=3, media_worker_capacity=0))
    assert [e.rule_id for e in fired] == ["encode_backlog"]


def test_stuck_gates_is_informational_after_seven_days() -> None:
    fired = evaluate(Signals(oldest_awaiting_input_age_days=STUCK_GATE_DAYS + 0.5))
    assert fired[0].rule_id == "stuck_gates"
    assert fired[0].severity is AlertSeverity.INFO
    assert evaluate(Signals(oldest_awaiting_input_age_days=STUCK_GATE_DAYS)) == ()


def test_thresholds_match_the_documented_numbers() -> None:
    assert QUEUE_STARVATION_AGE_S == 900
    assert STALL_RATE_LIMIT == 0.10
    assert PROVIDER_ERROR_RATE_LIMIT == 0.05
    assert BALANCE_FLOOR_DAYS == 3.0
    assert QC_COLLAPSE_DROP_PP == 0.15
    assert ENCODE_BACKLOG_FACTOR == 2.0
    assert STUCK_GATE_DAYS == 7.0


def test_evaluate_returns_events_in_declaration_order() -> None:
    """Stable ordering, so a simulation asserting on it does not go flaky."""
    fired = evaluate(
        Signals(
            oldest_ready_step_age_s=QUEUE_STARVATION_AGE_S + 1,
            provider_balance_usd=10.0,
            forecast_daily_spend_usd=35.0,
        )
    )
    assert [e.rule_id for e in fired] == ["queue_starvation", "balance_floor"]


def test_evaluate_can_be_narrowed_to_a_subset() -> None:
    signals = Signals(
        oldest_ready_step_age_s=QUEUE_STARVATION_AGE_S + 1,
        provider_balance_usd=10.0,
        forecast_daily_spend_usd=35.0,
    )
    assert [e.rule_id for e in evaluate(signals, only=("balance_floor",))] == ["balance_floor"]


# -- export -------------------------------------------------------------------- #


def test_export_rules_produces_a_prometheus_shaped_group() -> None:
    exported = export_rules()
    rules = exported["groups"][0]["rules"]
    assert exported["groups"][0]["name"] == "pfs"
    assert len(rules) == len(ALERTS)
    for rule in rules:
        assert rule["expr"]
        assert rule["labels"]["severity"] in {s.value for s in AlertSeverity}
        assert rule["annotations"]["why"]
        assert rule["for"].endswith("s")


def test_export_rules_carries_the_sustained_window() -> None:
    """`for_duration_s` is not applied by `evaluate` — the backend has the time series — so it
    has to survive the export or it is lost entirely."""
    exported = {r["alert"]: r for r in export_rules()["groups"][0]["rules"]}
    assert exported["queue_starvation"]["for"] == "300s"
    assert exported["balance_floor"]["for"] == "0s"


def test_alerts_by_id_is_complete() -> None:
    assert len(ALERTS_BY_ID) == len(ALERTS)


@pytest.mark.parametrize("rule", ALERTS, ids=lambda r: r.id)
def test_every_rule_names_a_dashboard(rule) -> None:
    """A runbook pointing at a dashboard that does not exist wastes the first minutes of an
    incident; `dashboards.validate_all()` checks the reference resolves."""
    assert rule.dashboard
