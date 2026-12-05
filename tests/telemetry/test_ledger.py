"""The Prompt Ledger: the row, exactly-once writing, and the BI queries it exists for."""

from __future__ import annotations

import json
import re
from pathlib import Path

import pytest

from pfs_contracts.domain.enums import (
    ClipRole,
    FailureKind,
    GenMode,
    QCVerdict,
    Severity,
)
from pfs_contracts.domain.errors import (
    BalanceExhausted,
    DownloadStalled,
    InvalidPayload,
    ProviderApiError,
    ProviderError,
    TaskStalled,
)
from pfs_contracts.domain.values import ModelPayload, QCMetric, QCReport
from pfs_telemetry.deidentify import DeidentConfig, Identifiers
from pfs_telemetry.ledger import (
    LEDGER_DDL,
    LEDGER_TABLE,
    METRIC_COLUMNS,
    QC_METRIC_COLUMNS,
    GenerationOutcome,
    InMemoryLedgerRepository,
    LedgerRepository,
    LedgerRow,
    LedgerWriter,
    cost_per_accepted_second,
    insert_statement,
    ledger_columns,
    pass_rate,
    pass_rate_by_device_family,
    repair_rule_success,
    retry_factor,
    row_params,
    taste_gap,
)
from pfs_telemetry.metrics import M
from pfs_telemetry.otel import Telemetry

from .conftest import collect

IDENTIFIERS = Identifiers(descriptors=("man in grey basketball t-shirt",), names=("Yossi",))

PROMPT = "Yossi, the man in grey basketball t-shirt, raises the glass."


def payload(**overrides: object) -> ModelPayload:
    """A compiled request, as S5's compiler produces it.

    `attachments` are paths, not the transmitted data URIs — the amendment to `docs/02 §7` that
    keeps the ledger queryable rather than storing ~10 MB of base64 per row.
    """
    base: dict[str, object] = {
        "model_id": "minimax-h3",
        "mode": GenMode.KEYFRAME,
        "prompt": PROMPT,
        "body": {"model": "MiniMax-Hailuo-3.0", "prompt": PROMPT, "duration": 5},
        "resolution": "2K",
        "duration_s": 5,
        "attachments": (Path("chain/clip-06_last.png"), Path("anchors/asset-102.png")),
        "asserted_clauses": ("a glass is already on the table",),
    }
    return ModelPayload(**{**base, **overrides})  # type: ignore[arg-type]


def outcome(**overrides: object) -> GenerationOutcome:
    base: dict[str, object] = {
        "generation_id": "gen-1",
        "tenant_id": "tenant-dairyco",
        "project_id": "project-1",
        "clip_role": "body",
        "payload": payload(),
        "compiler_id": "h3-keyframe",
        "compiler_version": "1.2.0",
        "device_family": "object_occlusion",
        "attempt": 1,
        "identifiers": IDENTIFIERS,
        "ts": "2026-08-18T10:00:00+00:00",
    }
    return GenerationOutcome(**{**base, **overrides})  # type: ignore[arg-type]


def row(**overrides: object) -> LedgerRow:
    base: dict[str, object] = {
        "ts": "2026-08-18T10:00:00+00:00",
        "generation_id": "gen-1",
        "tenant_hash": "h",
        "project_hash": "p",
        "clip_role": "body",
        "model_id": "minimax-h3",
        "compiler_id": "h3-keyframe",
        "compiler_version": "1.2.0",
        "resolution": "2K",
        "duration_s": 5.0,
        "mode": GenMode.KEYFRAME,
        "device_family": "object_occlusion",
        "prompt_token_count": 9,
        "prompt_hash": "abc",
        "prompt_text": "<person_1> raises the glass.",
        "attempt": 1,
    }
    return LedgerRow(**{**base, **overrides})  # type: ignore[arg-type]


@pytest.fixture
def writer(deident: DeidentConfig) -> tuple[LedgerWriter, InMemoryLedgerRepository]:
    repository = InMemoryLedgerRepository()
    return LedgerWriter(repository, deident), repository


# -- the row ------------------------------------------------------------------- #


def test_the_row_carries_every_column_the_design_lists() -> None:
    """`docs/07 §5`. A missing column here cannot be backfilled — the row is written once."""
    columns = set(ledger_columns())
    for name in (
        "ts",
        "tenant_hash",
        "project_hash",
        "clip_role",
        "model_id",
        "compiler_id",
        "compiler_version",
        "resolution",
        "duration_s",
        "device_family",
        "occluder_kind",
        "occluder_entry",
        "brightness_class",
        "n_people",
        "n_person_actions",
        "prompt_token_count",
        "prompt_hash",
        "prompt_text",
        "attempt",
        "mutation_token",
        "repair_rule_applied",
        "qc_verdict",
        "qc_severity_max",
        "cost_usd",
        "latency_s",
        "accepted",
        "user_regenerated",
        *METRIC_COLUMNS,
    ):
        assert name in columns, f"{name} is in docs/07 §5 but missing from LedgerRow"


def test_the_six_added_columns_are_present_and_filed_as_a_ccr() -> None:
    """See `docs/ccr/telemetry-ledger-row-additions.md`. AC-M1-09 is unenforceable without a
    key, a zero-cost row is ambiguous without `billable` + `failure_kind`, and the payload
    hashes are the join back to the request that caused the outcome."""
    columns = set(ledger_columns())
    assert {
        "generation_id",
        "billable",
        "credits_consumed",
        "failure_kind",
        "payload_prompt_sha256",
        "payload_body_sha256",
    } <= columns


def test_the_row_is_immutable() -> None:
    with pytest.raises(ValueError, match="frozen"):
        row().accepted = True  # type: ignore[misc]


def test_the_ddl_matches_the_model_exactly() -> None:
    """The DDL is copied into a migration by whoever owns `migrations/`, so it must not drift."""
    create_table = LEDGER_DDL.split("CREATE TABLE", 1)[1].split(");", 1)[0]
    declared = set(re.findall(r"^  (\w+)\s", create_table, re.MULTILINE))
    assert declared == set(ledger_columns())
    assert LEDGER_TABLE in LEDGER_DDL


def test_the_ddl_indexes_the_two_queries_that_run_constantly() -> None:
    assert "ledger_generation_drift_idx" in LEDGER_DDL
    assert "ledger_generation_router_idx" in LEDGER_DDL


def test_insert_statement_is_parameterised_and_conflict_safe() -> None:
    statement = insert_statement()
    assert "ON CONFLICT (generation_id) DO NOTHING" in statement
    for column in ledger_columns():
        assert f"%({column})s" in statement


def test_row_params_covers_every_placeholder() -> None:
    assert set(row_params(row())) == set(ledger_columns())


# -- writing ------------------------------------------------------------------- #


def test_build_row_hashes_the_identifiers(
    writer: tuple[LedgerWriter, InMemoryLedgerRepository], deident: DeidentConfig
) -> None:
    built = writer[0].build_row(outcome())
    assert built.tenant_hash == deident.hash_id("tenant-dairyco")
    assert "tenant-dairyco" not in built.tenant_hash
    assert built.project_hash == deident.hash_id("project-1")


def test_build_row_deidentifies_the_prompt(
    writer: tuple[LedgerWriter, InMemoryLedgerRepository],
) -> None:
    built = writer[0].build_row(outcome())
    assert "Yossi" not in built.prompt_text
    assert "grey basketball t-shirt" not in built.prompt_text
    assert built.prompt_hash and built.prompt_token_count > 0


def test_build_row_refuses_an_identifiable_prompt(
    writer: tuple[LedgerWriter, InMemoryLedgerRepository],
) -> None:
    """Refuses the write rather than logging a warning: this table is retained forever."""
    with pytest.raises(ValueError, match="retained indefinitely"):
        writer[0].build_row(
            outcome(
                payload=payload(prompt="The woman adjusts her navy blouse."),
                identifiers=Identifiers(),
            )
        )


def test_build_row_maps_only_declared_measurements(
    writer: tuple[LedgerWriter, InMemoryLedgerRepository],
) -> None:
    built = writer[0].build_row(
        outcome(metrics={"m_join": 3.1, "m_dissolve_detected": True, "m_invented": 9.0})
    )
    assert built.m_join == 3.1
    assert built.m_dissolve_detected is True
    assert not hasattr(built, "m_invented")


def test_the_clock_is_injectable(deident: DeidentConfig) -> None:
    repository = InMemoryLedgerRepository()
    writer = LedgerWriter(repository, deident, clock=lambda: "2030-01-01T00:00:00+00:00")
    assert writer.record(outcome(ts=None)).ts == "2030-01-01T00:00:00+00:00"


def test_record_writes_one_row(writer: tuple[LedgerWriter, InMemoryLedgerRepository]) -> None:
    instance, repository = writer
    instance.record(outcome())
    assert len(repository) == 1


def test_record_is_idempotent_on_generation_id(
    writer: tuple[LedgerWriter, InMemoryLedgerRepository],
) -> None:
    """AC-M1-09 under duplicate delivery. Returns the stored row, never raises: a retried
    worker must not fail because its predecessor already did the bookkeeping."""
    instance, repository = writer
    first = instance.record(outcome(cost_usd=0.65, billable=True))
    second = instance.record(outcome(cost_usd=99.0, billable=True))
    assert len(repository) == 1
    assert second.cost_usd == first.cost_usd == 0.65


def test_a_402_writes_a_zero_cost_row_with_a_reason(
    writer: tuple[LedgerWriter, InMemoryLedgerRepository],
) -> None:
    """Nothing is charged on a 402, so the optimistic cost the caller passed is zeroed."""
    instance, repository = writer
    written = instance.record_provider_error(
        outcome(cost_usd=0.65, credits_consumed=8.0, billable=True, accepted=True),
        BalanceExhausted("insufficient_balance_error (1008)"),
    )
    assert written.billable is False
    assert written.cost_usd == 0.0
    assert written.credits_consumed == 0.0
    assert written.accepted is False
    assert written.failure_kind is FailureKind.BALANCE
    assert len(repository) == 1


def test_a_stalled_download_is_recorded_as_billable(
    writer: tuple[LedgerWriter, InMemoryLedgerRepository],
) -> None:
    """The case that makes `vendor_charged` load-bearing rather than decorative.

    The video existed server-side the whole time and the vendor billed for it once. Recording it
    as free understates COGS and tells whoever reads the row that regenerating costs nothing,
    when the correct action is to re-fetch (`docs/06 §5.2`).
    """
    instance, _ = writer
    written = instance.record_provider_error(
        outcome(cost_usd=0.65, credits_consumed=8.0, billable=True),
        DownloadStalled("stalled at 262144 bytes"),
    )
    assert written.failure_kind is FailureKind.DOWNLOAD
    assert written.billable is True
    assert written.cost_usd == 0.65
    assert written.credits_consumed == 8.0
    assert written.accepted is False


@pytest.mark.parametrize(
    ("error", "kind", "billable"),
    [
        (BalanceExhausted("402"), FailureKind.BALANCE, False),
        (ProviderApiError("503"), FailureKind.API_ERROR, False),
        (InvalidPayload("bad body"), FailureKind.INVALID_PAYLOAD, False),
        (TaskStalled("47 minutes"), FailureKind.STALLED, False),
        (DownloadStalled("262144"), FailureKind.DOWNLOAD, True),
    ],
)
def test_both_columns_come_from_the_error_not_from_the_cost(
    writer: tuple[LedgerWriter, InMemoryLedgerRepository],
    error: ProviderError,
    kind: FailureKind,
    billable: bool,
) -> None:
    written = writer[0].record_provider_error(
        outcome(cost_usd=0.65, credits_consumed=8.0, billable=True), error
    )
    assert written.failure_kind is kind
    assert written.billable is billable


def test_the_writer_counts_rows_and_duplicates(
    telemetry: Telemetry, deident: DeidentConfig
) -> None:
    """A non-zero duplicate count is a real signal: a stage retried past its idempotency
    boundary, i.e. the stall-race the platform absorbs."""
    repository = InMemoryLedgerRepository()
    instance = LedgerWriter(repository, deident, telemetry=telemetry)
    instance.record(outcome())
    instance.record(outcome())
    points = collect(telemetry)
    assert points[M.LEDGER_ROWS][0][0] == 1
    assert points[M.LEDGER_DUPLICATES_SUPPRESSED][0][0] == 1


def test_the_in_memory_repository_satisfies_the_protocol() -> None:
    assert isinstance(InMemoryLedgerRepository(), LedgerRepository)


def test_the_repository_rejects_a_duplicate_the_way_the_index_would() -> None:
    repository = InMemoryLedgerRepository()
    assert repository.insert(row()) is True
    assert repository.insert(row(cost_usd=9.0)) is False
    assert repository.get("gen-1") is not None
    assert repository.get("nope") is None
    assert len(repository.rows()) == 1


# -- the BI queries ------------------------------------------------------------ #


def test_pass_rate_counts_first_attempts_only_by_default() -> None:
    rows = [
        row(generation_id="a", attempt=1, qc_verdict="pass"),
        row(generation_id="b", attempt=1, qc_verdict="repair"),
        row(generation_id="c", attempt=2, qc_verdict="pass"),
    ]
    assert pass_rate(rows) == 0.5
    assert pass_rate(rows, first_attempt_only=False) == pytest.approx(2 / 3)


def test_pass_rate_of_an_empty_window_is_zero_not_an_error() -> None:
    assert pass_rate([]) == 0.0


def test_retry_factor_is_generations_over_accepted_clips() -> None:
    rows = [
        row(generation_id="a", accepted=False),
        row(generation_id="b", accepted=False),
        row(generation_id="c", accepted=True),
    ]
    assert retry_factor(rows) == 3.0


def test_retry_factor_is_zero_on_a_quiet_window() -> None:
    """Not infinity: an alert comparing a threshold against `inf` fires on an empty window, and
    a quiet hour is not an incident."""
    assert retry_factor([row(accepted=False)]) == 0.0
    assert retry_factor([]) == 0.0


def test_cost_per_accepted_second_includes_rejected_attempts() -> None:
    """Dividing accepted cost by accepted seconds understates unit cost by the whole retry
    factor — which is the number this metric exists to expose."""
    rows = [
        row(generation_id="a", cost_usd=0.65, duration_s=5.0, accepted=False),
        row(generation_id="b", cost_usd=0.65, duration_s=5.0, accepted=True),
    ]
    assert cost_per_accepted_second(rows) == pytest.approx(0.26)


def test_cost_per_accepted_second_is_zero_with_nothing_accepted() -> None:
    assert cost_per_accepted_second([row(accepted=False)]) == 0.0
    assert cost_per_accepted_second([]) == 0.0


def test_pass_rate_by_device_family_feeds_the_router() -> None:
    rows = [
        row(generation_id="a", device_family="object_occlusion", attempt=1, qc_verdict="pass"),
        row(generation_id="b", device_family="object_occlusion", attempt=1, qc_verdict="pass"),
        row(generation_id="c", device_family="environment", attempt=1, qc_verdict="repair"),
    ]
    assert pass_rate_by_device_family(rows) == {"object_occlusion": 1.0, "environment": 0.0}


def test_repair_rule_success_identifies_a_worthless_rule() -> None:
    rows = [
        row(generation_id="a", repair_rule_applied="frame_edge_entry", accepted=True),
        row(generation_id="b", repair_rule_applied="frame_edge_entry", accepted=False),
        row(generation_id="c", repair_rule_applied="brighten_occluder", accepted=False),
        row(generation_id="d", repair_rule_applied=None, accepted=True),
    ]
    assert repair_rule_success(rows) == {"frame_edge_entry": 0.5, "brighten_occluder": 0.0}


def test_taste_gap_measures_where_qc_and_the_user_disagree() -> None:
    rows = [
        row(generation_id="a", qc_verdict="pass", user_regenerated=True),
        row(generation_id="b", qc_verdict="pass", user_regenerated=False),
        row(generation_id="c", qc_verdict="repair", user_regenerated=True),
    ]
    assert taste_gap(rows) == 0.5
    assert taste_gap([]) == 0.0


# -- ModelPayload as the input type ------------------------------------------- #


def test_the_payload_is_the_source_of_the_request_columns(
    writer: tuple[LedgerWriter, InMemoryLedgerRepository],
) -> None:
    """`model_id`, `resolution` and `duration_s` come from `ModelPayload`, not from a parallel
    local shape that could drift from what was actually sent."""
    built = writer[0].build_row(outcome())
    assert built.model_id == "minimax-h3"
    assert built.resolution == "2K"
    assert built.duration_s == 5.0


def test_the_row_records_the_payload_hashes(
    writer: tuple[LedgerWriter, InMemoryLedgerRepository],
) -> None:
    built = writer[0].build_row(outcome())
    expected = payload()
    assert built.payload_prompt_sha256 == expected.prompt_sha256
    assert built.payload_body_sha256 == expected.body_sha256


def test_the_payload_hash_is_a_hash_not_the_prompt(
    writer: tuple[LedgerWriter, InMemoryLedgerRepository],
) -> None:
    """The join key must not reintroduce what the de-identified column removed."""
    built = writer[0].build_row(outcome())
    assert PROMPT not in (built.payload_prompt_sha256 or "")
    assert "Yossi" not in (built.payload_prompt_sha256 or "")
    assert len(built.payload_prompt_sha256 or "") == 64


def test_a_changed_prompt_changes_the_join_key(
    writer: tuple[LedgerWriter, InMemoryLedgerRepository],
) -> None:
    """Two generations of the same clip with different wording must be distinguishable, which is
    what makes "which clause correlates with which failure" answerable."""
    first = writer[0].build_row(outcome())
    second = writer[0].build_row(
        outcome(payload=payload(prompt=PROMPT + " No hold on the final frame."))
    )
    assert first.payload_prompt_sha256 != second.payload_prompt_sha256


def test_the_ddl_indexes_the_payload_join() -> None:
    assert "ledger_generation_payload_idx" in LEDGER_DDL


def test_the_payload_carries_paths_not_data_uris() -> None:
    """The amendment to `docs/02 §7`. The literal request body is ~10 MB of base64 per keyframe
    generation; storing that per row would make the ledger unqueryable, and queryable is its
    entire value (`docs/07 §5`)."""
    for attachment in payload().attachments:
        assert isinstance(attachment, Path)
        assert "base64" not in str(attachment)
    assert len(json.dumps(payload().body)) < 1_000


def test_the_body_hash_is_order_independent() -> None:
    """Two dicts with the same content must hash the same, or a retry that rebuilt the body in a
    different key order would look like a different request."""
    a = payload(body={"a": 1, "b": 2})
    b = payload(body={"b": 2, "a": 1})
    assert a.body_sha256 == b.body_sha256


# -- failure_kind uses the contract vocabulary -------------------------------- #


def test_failure_kind_must_be_a_contract_value() -> None:
    """A BI dimension with per-section spellings cannot be grouped. Typed on the field now, so
    the invalid value never reaches the writer."""
    with pytest.raises(ValueError, match="failure_kind"):
        outcome(failure_kind="insufficient_balance")


@pytest.mark.parametrize("kind", [k.value for k in FailureKind])
def test_every_contract_failure_kind_is_accepted(
    writer: tuple[LedgerWriter, InMemoryLedgerRepository], kind: str
) -> None:
    assert writer[0].build_row(outcome(failure_kind=kind)).failure_kind == kind


def test_the_contract_enums_are_enforced_on_every_dimension() -> None:
    """`LedgerRow` points at the contract shapes, so an invented value cannot be constructed —
    no writer-side validation to forget."""
    for field, bad in (
        ("clip_role", "hero_shot"),
        ("device_family", "thing_crosses_lens"),
        ("qc_verdict", "looks_fine"),
        ("qc_severity_max", "quite_bad"),
        ("occluder_kind", "sparkles"),
    ):
        with pytest.raises(ValueError, match=field):
            row(**{field: bad})


# -- QCReport as the verdict source ------------------------------------------- #


def qc_report(*metrics: QCMetric, verdict: QCVerdict = QCVerdict.REPAIR) -> QCReport:
    return QCReport(clip_id="clip-07", verdict=verdict, metrics=metrics)


def test_the_report_supplies_verdict_severity_and_measurements(
    writer: tuple[LedgerWriter, InMemoryLedgerRepository],
) -> None:
    built = writer[0].build_row(
        outcome(
            qc=qc_report(
                QCMetric(
                    name="join",
                    value=8.4,
                    threshold=4.0,
                    passed=False,
                    severity=Severity.DEGRADING,
                    reason="join_seam_visible",
                ),
                QCMetric(name="brightness", value=1.2, passed=True),
            )
        )
    )
    assert built.qc_verdict is QCVerdict.REPAIR
    assert built.qc_severity_max is Severity.DEGRADING
    assert built.m_join == 8.4
    assert built.m_brightness == 1.2


def test_the_report_wins_over_the_loose_fields(
    writer: tuple[LedgerWriter, InMemoryLedgerRepository],
) -> None:
    """Only the report knows about suppression and reasons, so it cannot be the loser."""
    built = writer[0].build_row(
        outcome(
            qc_verdict=QCVerdict.PASS,
            qc=qc_report(QCMetric(name="join", value=1.0, passed=True), verdict=QCVerdict.REPAIR),
        )
    )
    assert built.qc_verdict is QCVerdict.REPAIR


def test_a_suppressed_metric_is_written_as_null(
    writer: tuple[LedgerWriter, InMemoryLedgerRepository],
) -> None:
    """`role == END_CARD` suppresses freeze metrics because the frozen tail is intentional. A
    NULL is skipped by every aggregate; the measured value would be a phantom failure forever."""
    built = writer[0].build_row(
        outcome(
            clip_role=ClipRole.END_CARD,
            qc=qc_report(
                QCMetric(
                    name="freeze_samples",
                    value=31.0,
                    passed=False,
                    severity=Severity.DEGRADING,
                    reason="frozen_samples",
                    suppressed=True,
                ),
                QCMetric(name="join", value=2.9, passed=True),
                verdict=QCVerdict.PASS,
            ),
        )
    )
    assert built.m_freeze_samples is None
    assert built.m_join == 2.9
    assert built.qc_suppressed_count == 1


def test_a_suppressed_metric_does_not_set_the_reason(
    writer: tuple[LedgerWriter, InMemoryLedgerRepository],
) -> None:
    """A context override means the metric does not apply — surfacing its reason would put
    'end_card' on the failure-reasons panel as though it were a defect."""
    built = writer[0].build_row(
        outcome(
            qc=qc_report(
                QCMetric(
                    name="freeze_samples",
                    value=31.0,
                    passed=False,
                    severity=Severity.BLOCKING,
                    reason="frozen_samples",
                    suppressed=True,
                ),
                verdict=QCVerdict.PASS,
            )
        )
    )
    assert built.qc_reason is None
    assert built.qc_severity_max is Severity.COSMETIC


def test_the_reason_comes_from_the_worst_failing_metric(
    writer: tuple[LedgerWriter, InMemoryLedgerRepository],
) -> None:
    """The corpus case is `clip_16b`: it must be graded on `dead_hold_too_long`, not on
    `frozen_samples` — same metric family, and only the reason separates a correct verdict from
    a coincidentally right one (AC-G-01)."""
    built = writer[0].build_row(
        outcome(
            qc=qc_report(
                QCMetric(
                    name="freeze_samples",
                    value=4.0,
                    passed=False,
                    severity=Severity.COSMETIC,
                    reason="frozen_samples",
                ),
                QCMetric(
                    name="dead_hold_s",
                    value=0.67,
                    passed=False,
                    severity=Severity.DEGRADING,
                    reason="dead_hold_too_long",
                ),
            )
        )
    )
    assert built.qc_reason == "dead_hold_too_long"


def test_metric_names_are_accepted_with_or_without_the_column_prefix(
    writer: tuple[LedgerWriter, InMemoryLedgerRepository],
) -> None:
    """S7 owns the metric names; either spelling lands in the right column."""
    bare = writer[0].build_row(outcome(qc=qc_report(QCMetric(name="join", value=3.0))))
    prefixed = writer[0].build_row(outcome(qc=qc_report(QCMetric(name="m_join", value=3.0))))
    assert bare.m_join == prefixed.m_join == 3.0


def test_an_unmapped_metric_is_dropped_not_blobbed(
    writer: tuple[LedgerWriter, InMemoryLedgerRepository],
) -> None:
    built = writer[0].build_row(
        outcome(qc=qc_report(QCMetric(name="vibe_score", value=9.0), QCMetric(name="join", value=3.0)))
    )
    assert built.m_join == 3.0
    assert "vibe" not in built.model_dump_json()


def test_a_passing_report_records_no_reason(
    writer: tuple[LedgerWriter, InMemoryLedgerRepository],
) -> None:
    built = writer[0].build_row(
        outcome(qc=qc_report(QCMetric(name="join", value=2.0, passed=True), verdict=QCVerdict.PASS))
    )
    assert built.qc_reason is None
    assert built.qc_suppressed_count == 0


def test_the_mode_column_comes_from_the_payload(
    writer: tuple[LedgerWriter, InMemoryLedgerRepository],
) -> None:
    """Keyframe and reference mode have different pass rates; `compiler_id` implies the mode
    today but the provider's own contract is `GenMode`."""
    assert writer[0].build_row(outcome()).mode is GenMode.KEYFRAME
    reference = writer[0].build_row(outcome(payload=payload(mode=GenMode.REFERENCE)))
    assert reference.mode is GenMode.REFERENCE


def test_every_qc_metric_column_is_reachable_by_name() -> None:
    """A metric S7 emits that maps to no column is invisible, so the map must cover them all."""
    assert set(QC_METRIC_COLUMNS.values()) == set(METRIC_COLUMNS)
