"""Dashboards as code. The point of these tests is that a dashboard referencing a metric nobody
emits renders as an empty panel and passes every human review — so the check has to be mechanical.
"""

from __future__ import annotations

import pytest

from pfs_telemetry.alerts import ALERTS
from pfs_telemetry.dashboards import (
    DASHBOARDS,
    DASHBOARDS_BY_ID,
    TARGETED_PANELS,
    Dashboard,
    DashboardValidationError,
    Panel,
    PanelKind,
    PanelSource,
    export,
    validate_all,
)
from pfs_telemetry.ledger import ledger_columns
from pfs_telemetry.metrics import METRIC_NAMES


def test_the_shipped_dashboard_set_validates() -> None:
    validate_all()


def test_all_four_documented_planes_have_a_dashboard() -> None:
    """`docs/07 §3`: service health, pipeline quality, product/business, safety/compliance —
    plus the prompt ledger, which `docs/07 §5` calls the asset."""
    assert set(DASHBOARDS_BY_ID) == {
        "service-health",
        "pipeline-quality",
        "cost-and-credits",
        "product-funnel",
        "safety-compliance",
        "prompt-ledger",
    }


def test_every_metric_panel_names_a_series_we_emit() -> None:
    for dashboard in DASHBOARDS:
        for panel in dashboard.panels:
            if panel.source is PanelSource.METRIC:
                for metric in panel.metrics:
                    assert metric in METRIC_NAMES, f"{dashboard.id}/{panel.id}: {metric}"


def test_every_ledger_panel_queries_the_warehouse_table() -> None:
    for dashboard in DASHBOARDS:
        for panel in dashboard.panels:
            if panel.source is PanelSource.LEDGER:
                assert "ledger_generation" in panel.query, f"{dashboard.id}/{panel.id}"


def test_ledger_panels_only_reference_real_columns() -> None:
    known = set(ledger_columns())
    for dashboard in DASHBOARDS:
        for panel in dashboard.panels:
            for token in panel.query.replace("(", " ").replace(")", " ").split():
                cleaned = token.strip(",;'\"").split("::")[0]
                if cleaned.startswith(("m_", "qc_")):
                    assert cleaned in known, f"{dashboard.id}/{panel.id}: {cleaned}"


def test_the_quality_panels_state_their_targets() -> None:
    """`docs/07 §3.2` gives a number for each. A chart without its target is unactionable."""
    for key in TARGETED_PANELS:
        dashboard_id, panel_id = key.split("/")
        panel = next(p for p in DASHBOARDS_BY_ID[dashboard_id].panels if p.id == panel_id)
        assert panel.target


def test_every_alert_dashboard_reference_resolves() -> None:
    for rule in ALERTS:
        assert rule.dashboard in DASHBOARDS_BY_ID


def test_the_master_quality_metric_is_on_a_dashboard() -> None:
    panel = next(p for p in DASHBOARDS_BY_ID["pipeline-quality"].panels if p.id == "first-pass-rate")
    assert "65%" in panel.target


def test_the_planes_are_not_mixed_in_one_panel() -> None:
    """`docs/07 §1` separates them so BI never contends with the API write path."""
    for dashboard in DASHBOARDS:
        for panel in dashboard.panels:
            assert not (panel.metrics and panel.query), f"{dashboard.id}/{panel.id}"


def test_export_returns_a_serialisable_payload() -> None:
    payload = export()
    assert payload["version"] == 1
    assert len(payload["dashboards"]) == len(DASHBOARDS)
    assert all(isinstance(d["id"], str) for d in payload["dashboards"])


# -- the validator itself ------------------------------------------------------ #


def _patch(monkeypatch: pytest.MonkeyPatch, dashboards: tuple[Dashboard, ...]) -> None:
    monkeypatch.setattr("pfs_telemetry.dashboards.DASHBOARDS", dashboards)


def test_validator_catches_a_misspelled_metric(monkeypatch: pytest.MonkeyPatch) -> None:
    bad = Dashboard(
        id="service-health",
        title="x",
        description="x",
        panels=(
            Panel(
                id="p",
                title="t",
                kind=PanelKind.STAT,
                source=PanelSource.METRIC,
                metrics=("pfs.requsts",),
            ),
        ),
    )
    _patch(monkeypatch, (bad,))
    with pytest.raises(DashboardValidationError, match="would render empty"):
        validate_all()


def test_validator_catches_a_metric_panel_with_no_metrics(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    bad = Dashboard(
        id="service-health",
        title="x",
        description="x",
        panels=(Panel(id="p", title="t", kind=PanelKind.STAT, source=PanelSource.METRIC),),
    )
    _patch(monkeypatch, (bad,))
    with pytest.raises(DashboardValidationError, match="declares no metrics"):
        validate_all()


def test_validator_catches_a_ledger_panel_naming_a_nonexistent_column(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    bad = Dashboard(
        id="service-health",
        title="x",
        description="x",
        panels=(
            Panel(
                id="p",
                title="t",
                kind=PanelKind.STAT,
                source=PanelSource.LEDGER,
                query="SELECT avg(m_smoothness) FROM ledger_generation",
            ),
        ),
    )
    _patch(monkeypatch, (bad,))
    with pytest.raises(DashboardValidationError, match="not a ledger_generation column"):
        validate_all()


def test_validator_catches_a_ledger_panel_reading_an_operational_table(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    bad = Dashboard(
        id="service-health",
        title="x",
        description="x",
        panels=(
            Panel(
                id="p",
                title="t",
                kind=PanelKind.STAT,
                source=PanelSource.LEDGER,
                query="SELECT count(*) FROM generation",
            ),
        ),
    )
    _patch(monkeypatch, (bad,))
    with pytest.raises(DashboardValidationError, match="must query ledger_generation"):
        validate_all()


def test_validator_catches_a_duplicate_panel_id(monkeypatch: pytest.MonkeyPatch) -> None:
    panel = Panel(
        id="p",
        title="t",
        kind=PanelKind.STAT,
        source=PanelSource.METRIC,
        metrics=("pfs.requests",),
    )
    _patch(
        monkeypatch,
        (Dashboard(id="service-health", title="x", description="x", panels=(panel, panel)),),
    )
    with pytest.raises(DashboardValidationError, match="duplicate panel id"):
        validate_all()


def test_validator_catches_a_dashboard_with_no_panels(monkeypatch: pytest.MonkeyPatch) -> None:
    _patch(monkeypatch, (Dashboard(id="service-health", title="x", description="x", panels=()),))
    with pytest.raises(DashboardValidationError, match="no panels"):
        validate_all()


def test_validator_catches_a_dangling_alert_dashboard_reference(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Every shipped alert points at a real dashboard; removing one must be caught."""
    _patch(
        monkeypatch,
        (
            Dashboard(
                id="somewhere-else",
                title="x",
                description="x",
                panels=(
                    Panel(
                        id="p",
                        title="t",
                        kind=PanelKind.STAT,
                        source=PanelSource.METRIC,
                        metrics=("pfs.requests",),
                    ),
                ),
            ),
        ),
    )
    with pytest.raises(DashboardValidationError, match="dead-end mid-incident"):
        validate_all()


def test_validator_reports_every_problem_at_once(monkeypatch: pytest.MonkeyPatch) -> None:
    _patch(monkeypatch, (Dashboard(id="nope", title="x", description="x", panels=()),))
    with pytest.raises(DashboardValidationError) as excinfo:
        validate_all()
    assert excinfo.value.args[0].count(";") >= 1


# -- suppression and grading reason ------------------------------------------- #


def test_no_panel_hardcodes_qcs_suppression_rule() -> None:
    """Suppression is QC's decision, recorded as a NULL measurement. A panel filtering on
    `clip_role` instead would encode today's rule in SQL and go stale the moment S7 suppresses
    something else — while showing a phantom failure rate until then."""
    for dashboard in DASHBOARDS:
        for panel in dashboard.panels:
            assert "end_card" not in panel.query, f"{dashboard.id}/{panel.id}"


def test_the_freeze_panel_excludes_suppressed_metrics_by_null() -> None:
    panel = next(p for p in DASHBOARDS_BY_ID["pipeline-quality"].panels if p.id == "freeze-by-duration")
    assert "m_freeze_samples IS NOT NULL" in panel.query


def test_failures_are_grouped_by_reason_not_by_metric_name() -> None:
    """AC-G-01 grades the reason: metric name is too coarse to pick a repair rung from."""
    panel = next(p for p in DASHBOARDS_BY_ID["pipeline-quality"].panels if p.id == "failure-reasons")
    assert "qc_reason" in panel.query
    assert "GROUP BY" in panel.query


def test_suppression_itself_is_visible() -> None:
    """A suppression rule firing broadly is mis-tuned, the same way a policy rule overridden 90%
    of the time is mis-tuned — so it gets a panel rather than staying invisible."""
    panel = next(p for p in DASHBOARDS_BY_ID["pipeline-quality"].panels if p.id == "suppression-rate")
    assert "qc_suppressed_count" in panel.query


def test_clause_correlation_includes_the_reason() -> None:
    panel = next(p for p in DASHBOARDS_BY_ID["prompt-ledger"].panels if p.id == "clause-correlation")
    assert "qc_reason" in panel.query
