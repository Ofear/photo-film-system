"""The coverage report is only worth having if it cannot lie.

These tests check the report against the code it describes: every dashboard, alert, metric and
ledger column it names must exist, every one of the user's ten words must be present in the order
they said them, and the committed markdown must match what the code generates.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from pfs_telemetry.alerts import ALERTS_BY_ID
from pfs_telemetry.coverage import (
    COVERAGE,
    REQUIREMENT_WORDS,
    CoverageItem,
    CoverageStatus,
    CoverageValidationError,
    coverage_by_status,
    render_markdown,
    validate_coverage,
)
from pfs_telemetry.dashboards import DASHBOARDS_BY_ID
from pfs_telemetry.ledger import ledger_columns
from pfs_telemetry.metrics import METRIC_NAMES

REPORT = Path(__file__).resolve().parents[2] / "src" / "pfs_telemetry" / "MONITORING-COVERAGE.md"


def test_the_report_validates() -> None:
    validate_coverage()


def test_all_ten_words_from_the_requirement_are_covered_in_order() -> None:
    """The requirement verbatim: "monitor everything, usage, errors, users, servers, stability,
    credits, subscribers, prompts, workflows, bi"."""
    assert tuple(item.requirement for item in COVERAGE) == REQUIREMENT_WORDS
    assert len(REQUIREMENT_WORDS) == 10


def test_every_named_dashboard_alert_metric_and_column_exists() -> None:
    known_columns = set(ledger_columns())
    for item in COVERAGE:
        for dashboard_id in item.dashboards:
            assert dashboard_id in DASHBOARDS_BY_ID, f"{item.requirement}: {dashboard_id}"
        for alert_id in item.alerts:
            assert alert_id in ALERTS_BY_ID, f"{item.requirement}: {alert_id}"
        for metric in item.metrics:
            assert metric in METRIC_NAMES, f"{item.requirement}: {metric}"
        for column in item.ledger_fields:
            assert column in known_columns, f"{item.requirement}: {column}"


def test_every_named_module_exists() -> None:
    import importlib

    for item in COVERAGE:
        for module in item.modules:
            importlib.import_module(f"pfs_telemetry.{module}")


def test_every_item_states_an_interpretation() -> None:
    """The user's word is one syllable; the measurable version of it is the deliverable."""
    for item in COVERAGE:
        assert len(item.interpretation) > 40, item.requirement


def test_a_partial_or_missing_item_names_its_gap_and_owner() -> None:
    for item in COVERAGE:
        if item.status is not CoverageStatus.COVERED:
            assert item.gap, item.requirement
            assert item.owner_of_gap, item.requirement


def test_the_known_gaps_are_reported_honestly() -> None:
    """Claiming these as covered because a panel exists would be exactly the failure
    `CLAUDE.md` warns about. Asserted explicitly so a future change cannot quietly upgrade them
    without also changing this test."""
    status = {item.requirement: item.status for item in COVERAGE}
    assert status["subscribers"] is CoverageStatus.NOT_COVERED
    assert status["servers"] is CoverageStatus.PARTIAL
    assert status["users"] is CoverageStatus.PARTIAL
    assert status["credits"] is CoverageStatus.PARTIAL
    assert status["bi"] is CoverageStatus.PARTIAL
    assert status["prompts"] is CoverageStatus.COVERED
    assert status["workflows"] is CoverageStatus.COVERED


def test_coverage_by_status_buckets_every_item() -> None:
    buckets = coverage_by_status()
    assert sum(len(words) for words in buckets.values()) == len(COVERAGE)
    assert "subscribers" in buckets["not_covered"]


def test_validate_rejects_a_claim_about_a_nonexistent_dashboard(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    broken = COVERAGE[0].model_copy(update={"dashboards": ("no-such-dashboard",)})
    monkeypatch.setattr("pfs_telemetry.coverage.COVERAGE", (broken, *COVERAGE[1:]))
    with pytest.raises(CoverageValidationError, match="unknown dashboard"):
        validate_coverage()


def test_validate_rejects_a_dropped_requirement(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("pfs_telemetry.coverage.COVERAGE", COVERAGE[:-1])
    with pytest.raises(CoverageValidationError, match="does not match the user's list"):
        validate_coverage()


def test_validate_rejects_an_unexplained_partial(monkeypatch: pytest.MonkeyPatch) -> None:
    """An unexplained partial is a claim, not a finding."""
    broken = COVERAGE[0].model_copy(update={"status": CoverageStatus.PARTIAL, "gap": ""})
    monkeypatch.setattr("pfs_telemetry.coverage.COVERAGE", (broken, *COVERAGE[1:]))
    with pytest.raises(CoverageValidationError, match="no gap is stated"):
        validate_coverage()


def test_validate_rejects_covered_with_a_gap(monkeypatch: pytest.MonkeyPatch) -> None:
    broken = COVERAGE[0].model_copy(
        update={"status": CoverageStatus.COVERED, "gap": "something", "owner_of_gap": "someone"}
    )
    monkeypatch.setattr("pfs_telemetry.coverage.COVERAGE", (broken, *COVERAGE[1:]))
    with pytest.raises(CoverageValidationError, match="claims COVERED while stating a gap"):
        validate_coverage()


def test_validate_rejects_an_ownerless_gap(monkeypatch: pytest.MonkeyPatch) -> None:
    broken = COVERAGE[2].model_copy(update={"owner_of_gap": ""})
    monkeypatch.setattr(
        "pfs_telemetry.coverage.COVERAGE", (*COVERAGE[:2], broken, *COVERAGE[3:])
    )
    with pytest.raises(CoverageValidationError, match="gap has no owner"):
        validate_coverage()


def test_the_rendered_report_names_every_requirement() -> None:
    rendered = render_markdown()
    for word in REQUIREMENT_WORDS:
        assert f"**{word}**" in rendered
    assert "covered:" in rendered
    assert "not covered:" in rendered


def test_the_committed_report_is_up_to_date() -> None:
    """Generated, not hand-written, so it cannot drift from the code it describes.

    Regenerate with:
        python -c "from pfs_telemetry.coverage import render_markdown; \
print(render_markdown(), end='')" > src/pfs_telemetry/MONITORING-COVERAGE.md
    """
    assert REPORT.exists(), f"missing {REPORT}"
    assert REPORT.read_text() == render_markdown()


def test_a_coverage_item_is_immutable() -> None:
    with pytest.raises(ValueError, match="frozen"):
        COVERAGE[0].status = CoverageStatus.NOT_COVERED  # type: ignore[misc]


def test_coverage_item_rejects_an_invented_field() -> None:
    with pytest.raises(ValueError, match="Extra inputs"):
        CoverageItem(
            requirement="usage",
            status=CoverageStatus.COVERED,
            interpretation="x",
            invented=True,  # type: ignore[call-arg]
        )
