"""The Prompt Ledger — `ledger_generation`, one immutable row per generation.

`docs/07 §5` and `docs/07 §7`: write this row from **day one**, because it is one insert per
generation and **it cannot be reconstructed retroactively**. Everything the product's
learning loop needs — pass rate per device family per model, which repair-ladder rules
actually work, which prompt clauses correlate with which failure, model drift, and where user
taste diverges from QC — is a `GROUP BY` over this table and nothing else.

Three properties this module is responsible for:

1. **Exactly one row per generation, billable or not** (`AC-M1-09`). Enforced on
   `generation_id`, not by the caller remembering. A generation the vendor never charged for
   still gets a row with `cost_usd = 0` and a `failure_kind`, because otherwise attempt
   counts, pass rates and COGS are all quietly wrong (`docs/03 §1`, billing rule 4) — the
   denominators would only contain the attempts that worked.
2. **De-identified before it lands.** The writer takes raw ids and the compiled `ModelPayload`
   and stores neither verbatim: hashes in, placeholders in, and a residual sweep that *refuses
   the write* rather than logging a warning. See `deidentify.py`.
3. **Append-only.** No update path exists on this table on purpose. A correction is a new
   row in a correction table owned by whoever needs it; a mutable analytical fact makes every
   historical query irreproducible.
"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any, Final, Protocol, runtime_checkable

from pydantic import BaseModel, ConfigDict, Field

from pfs_contracts.domain.enums import (
    BrightnessClass,
    ClipRole,
    DeviceFamily,
    EntryMode,
    FailureKind,
    GenMode,
    OccluderKind,
    QCVerdict,
    Severity,
)
from pfs_contracts.domain.errors import ProviderError
from pfs_contracts.domain.values import ModelPayload, QCReport

from .deidentify import (
    DeidentConfig,
    Identifiers,
    assert_deidentified,
    deidentify_prompt,
    prompt_fingerprint,
)
from .metrics import M

if TYPE_CHECKING:  # pragma: no cover - typing only
    from collections.abc import Callable, Iterable, Sequence

    from .otel import Telemetry


#: QC metric name -> ledger column. Accepts the bare name or the `m_`-prefixed column name, so
#: whichever spelling S7 emits lands in the right column. Anything unmapped is dropped rather
#: than blobbed into jsonb: an unqueryable metric is not a metric.
QC_METRIC_COLUMNS: Final[dict[str, str]] = {
    name.removeprefix("m_"): name
    for name in (
        "m_join",
        "m_brightness",
        "m_freeze_samples",
        "m_mean_motion",
        "m_dissolve_detected",
        "m_coverage_peak",
        "m_dead_hold_s",
        "m_lock_variance",
    )
}


def _columns_from_report(report: QCReport) -> tuple[dict[str, Any], str | None, int]:
    """Map a `QCReport` onto measurement columns, the grading reason, and a suppressed count.

    **A suppressed metric writes NULL, not its value.** `role == END_CARD` suppresses freeze
    metrics because that frozen tail is intentional, so its measured freeze is not a defect —
    and a NULL is skipped by every aggregate automatically. The alternative, filtering
    `clip_role <> 'end_card'` in each panel, copies QC's suppression rule into SQL where it
    silently goes stale the first time S7 suppresses something else, and until then shows a
    permanent phantom failure rate.

    The reason comes from the worst-severity failing metric, because **AC-G-01 grades the
    reason**: rejecting for the wrong reason means the metric was coincidentally right and will
    misfire on new material.
    """
    columns: dict[str, Any] = {}
    suppressed = 0
    for metric in report.metrics:
        if metric.suppressed:
            suppressed += 1
            continue
        column = QC_METRIC_COLUMNS.get(metric.name) or QC_METRIC_COLUMNS.get(
            metric.name.removeprefix("m_")
        )
        if column:
            columns[column] = metric.value
    order = (Severity.COSMETIC, Severity.DEGRADING, Severity.BLOCKING)
    failing = [m for m in report.metrics if not m.passed and not m.suppressed and m.reason]
    worst = max(failing, key=lambda m: order.index(m.severity), default=None)
    return columns, (worst.reason if worst else None), suppressed


class LedgerRow(BaseModel):
    """One generation, as retained forever.

    Frozen: an analytical fact that can be edited in memory will eventually be edited in the
    warehouse.

    Columns follow `docs/07 §5` with six additions, all recorded in
    `docs/ccr/telemetry-ledger-row-additions.md`: `generation_id` (exactly-once needs a key),
    `billable`, `credits_consumed` and `failure_kind` (a zero-cost row is otherwise
    indistinguishable from a free success, and "why did this attempt not bill?" is the first
    question asked of every COGS discrepancy), plus `payload_prompt_sha256` and
    `payload_body_sha256` from `ModelPayload` — the join back to the exact request that caused
    this outcome.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    # -- identity (pseudonymous) ------------------------------------------- #
    ts: str
    generation_id: str
    tenant_hash: str
    project_hash: str
    clip_role: ClipRole

    # -- what produced it -------------------------------------------------- #
    model_id: str
    compiler_id: str
    compiler_version: str
    resolution: str
    duration_s: float
    #: Keyframe vs reference is the provider's own contract (`GenMode`), and their pass rates
    #: differ enough to route on. `compiler_id` implies it today; storing it keeps the column
    #: true if a compiler ever emits both.
    mode: GenMode

    # -- creative shape ---------------------------------------------------- #
    device_family: DeviceFamily
    occluder_kind: OccluderKind | None = None
    occluder_entry: EntryMode | None = None
    brightness_class: BrightnessClass | None = None
    n_people: int = 0
    n_person_actions: int = 0

    # -- the prompt, de-identified ----------------------------------------- #
    prompt_token_count: int
    #: Hash of the **de-identified** text stored beside it. Drift detection is "same prompt
    #: hash, same model, worse metrics over time", so it must hash what is actually here —
    #: hashing the raw prompt would make the column unjoinable to its own text column.
    prompt_hash: str
    prompt_text: str

    #: `ModelPayload.prompt_sha256` / `.body_sha256` — hashes of the RAW compiled request.
    #:
    #: These are the join key back to `transition_spec.compiled_prompt` and to the generation's
    #: actual request body, which is the whole point of taking `ModelPayload` as input: an
    #: outcome that cannot be traced to the exact words that caused it is an outcome you cannot
    #: learn from. A hash of a prompt is not readable text, so it does not reintroduce the
    #: personal data the de-identified column exists to remove — it only enables the join, and
    #: only for someone who already holds the transactional row.
    payload_prompt_sha256: str | None = None
    payload_body_sha256: str | None = None

    # -- attempt lineage --------------------------------------------------- #
    attempt: int
    mutation_token: str | None = None
    repair_rule_applied: str | None = None

    # -- outcome ----------------------------------------------------------- #
    qc_verdict: QCVerdict | None = None
    qc_severity_max: Severity | None = None
    #: The worst failing metric's `reason`, which is what AC-G-01 actually grades. Quality
    #: panels group by this rather than by metric name: metric 6 failing because a prop never
    #: rendered is a different defect from metric 6 failing because a vapour build never
    #: happened, and they take different first rungs on the repair ladder.
    qc_reason: str | None = None
    #: How many metrics a context override switched off. Visible on purpose — a suppression rule
    #: firing on a large share of clips is mis-tuned, the same way an override rate of 90% means
    #: a policy rule is mis-tuned.
    qc_suppressed_count: int = 0

    # -- measurements (`docs/04`) ------------------------------------------ #
    m_join: float | None = None
    m_brightness: float | None = None
    m_freeze_samples: int | None = None
    m_mean_motion: float | None = None
    m_dissolve_detected: bool | None = None
    m_coverage_peak: float | None = None
    m_dead_hold_s: float | None = None
    m_lock_variance: float | None = None

    # -- economics & taste ------------------------------------------------- #
    cost_usd: float = 0.0
    credits_consumed: float = 0.0
    billable: bool = False
    failure_kind: FailureKind | None = None
    latency_s: float | None = None
    accepted: bool = False
    user_regenerated: bool = False


class GenerationOutcome(BaseModel):
    """What a caller hands the writer: raw ids and the compiled `ModelPayload`.

    Raw on purpose. The de-identification boundary is *inside* this package, so no other
    section has to remember to hash before writing — and there is exactly one place to audit
    when a regulator asks how the indefinite-retention table is protected.

    **The payload is the contract type, not a local shape.** `ModelPayload`
    (`pfs_contracts.domain.values`) already carries the prompt, the request body, the model,
    the mode, the resolution and the duration, along with `prompt_sha256`/`body_sha256`. Taking
    it whole means the ledger row and the generation that produced it agree by construction; a
    parallel local shape would drift the moment a compiler changed what it sends.

    Its `attachments` are filesystem paths rather than the transmitted data URIs, which is what
    makes this viable at all: the literal request body is ~10 MB of base64 per keyframe
    generation, and storing that per row would make the ledger unqueryable — and queryable is
    the ledger's entire value (`docs/07 §5`). S5 raised it; `docs/02 §7` was amended.

    Not frozen: this is an input DTO, and a section adding a measurement should not need a
    contract change to record it.
    """

    model_config = ConfigDict(extra="forbid")

    generation_id: str
    tenant_id: str
    project_id: str
    clip_role: str
    payload: ModelPayload
    compiler_id: str
    compiler_version: str
    device_family: DeviceFamily
    attempt: int

    identifiers: Identifiers = Field(default_factory=Identifiers)
    #: The QC verdict as one object. Preferred over the loose `qc_*`/`metrics` fields below:
    #: `QCReport` carries `suppressed` and `reason`, and neither can be reconstructed from a
    #: bare metric value. When both are given the report wins.
    qc: QCReport | None = None
    occluder_kind: OccluderKind | None = None
    occluder_entry: EntryMode | None = None
    brightness_class: BrightnessClass | None = None
    n_people: int = 0
    n_person_actions: int = 0
    mutation_token: str | None = None
    repair_rule_applied: str | None = None
    qc_verdict: QCVerdict | None = None
    qc_severity_max: Severity | None = None
    metrics: dict[str, float | int | bool | None] = Field(default_factory=dict)
    cost_usd: float = 0.0
    credits_consumed: float = 0.0
    billable: bool = False
    failure_kind: FailureKind | None = None
    latency_s: float | None = None
    accepted: bool = False
    user_regenerated: bool = False
    ts: str | None = None


#: `metrics` keys the writer maps onto columns. Anything else is dropped rather than stored
#: in a jsonb blob — an unqueryable metric is not a metric.
METRIC_COLUMNS: Final[tuple[str, ...]] = (
    "m_join",
    "m_brightness",
    "m_freeze_samples",
    "m_mean_motion",
    "m_dissolve_detected",
    "m_coverage_peak",
    "m_dead_hold_s",
    "m_lock_variance",
)


@runtime_checkable
class LedgerRepository(Protocol):
    """Storage for `ledger_generation`.

    A protocol, not a Postgres client: this package must build and be fully tested with no
    database, and the warehouse target is an ELT decision (`docs/03 §5`) that has not been
    made yet. `insert` returning a bool is the exactly-once seam — the real implementation
    uses `ON CONFLICT (generation_id) DO NOTHING` and reports whether a row was written.
    """

    def insert(self, row: LedgerRow) -> bool: ...
    def get(self, generation_id: str) -> LedgerRow | None: ...
    def rows(self) -> Sequence[LedgerRow]: ...


class InMemoryLedgerRepository:
    """Reference repository. Enforces the same uniqueness the real table's index does, so a
    test that passes here fails for the same reason production would (`CLAUDE.md`: a fake
    that's easier than reality is a lie nine sections inherit)."""

    def __init__(self) -> None:
        self._rows: dict[str, LedgerRow] = {}

    def insert(self, row: LedgerRow) -> bool:
        if row.generation_id in self._rows:
            return False
        self._rows[row.generation_id] = row
        return True

    def get(self, generation_id: str) -> LedgerRow | None:
        return self._rows.get(generation_id)

    def rows(self) -> Sequence[LedgerRow]:
        return tuple(self._rows.values())

    def __len__(self) -> int:
        return len(self._rows)


class LedgerWriter:
    """De-identifies, then writes exactly one row per generation.

    `telemetry` is optional so the writer works in a plain ELT job with no tracer configured;
    when present, it counts rows written and duplicates suppressed. A non-zero duplicate
    count is a real signal — it means a stage is being retried past its idempotency
    boundary, which is exactly the stall-race the platform absorbs (`CLAUDE.md` rule 7).
    """

    def __init__(
        self,
        repository: LedgerRepository,
        config: DeidentConfig,
        *,
        telemetry: Telemetry | None = None,
        clock: Callable[[], str] | None = None,
    ) -> None:
        self._repo = repository
        self._config = config
        self._telemetry = telemetry
        self._clock = clock or (lambda: datetime.now(UTC).isoformat())

    def build_row(self, outcome: GenerationOutcome) -> LedgerRow:
        """The de-identification pass, isolated so it can be tested without a repository."""
        payload = outcome.payload
        result = deidentify_prompt(payload.prompt, outcome.identifiers)
        assert_deidentified(result.text, outcome.identifiers)

        measurements: dict[str, Any] = {
            key: outcome.metrics.get(key) for key in METRIC_COLUMNS if key in outcome.metrics
        }
        verdict = outcome.qc_verdict
        severity = outcome.qc_severity_max
        reason: str | None = None
        suppressed = 0
        if outcome.qc is not None:
            # The report wins over the loose fields: it is the only source that knows which
            # metrics were suppressed and why a clip failed.
            report_columns, reason, suppressed = _columns_from_report(outcome.qc)
            measurements.update(report_columns)
            verdict = outcome.qc.verdict
            severity = outcome.qc.worst_severity
        return LedgerRow(
            ts=outcome.ts or self._clock(),
            generation_id=outcome.generation_id,
            tenant_hash=self._config.hash_id(outcome.tenant_id),
            project_hash=self._config.hash_id(outcome.project_id),
            clip_role=outcome.clip_role,
            model_id=payload.model_id,
            mode=payload.mode,
            compiler_id=outcome.compiler_id,
            compiler_version=outcome.compiler_version,
            resolution=payload.resolution,
            duration_s=float(payload.duration_s),
            device_family=outcome.device_family,
            payload_prompt_sha256=payload.prompt_sha256,
            payload_body_sha256=payload.body_sha256,
            occluder_kind=outcome.occluder_kind,
            occluder_entry=outcome.occluder_entry,
            brightness_class=outcome.brightness_class,
            n_people=outcome.n_people,
            n_person_actions=outcome.n_person_actions,
            prompt_token_count=len(result.text.split()),
            prompt_hash=prompt_fingerprint(result.text),
            prompt_text=result.text,
            attempt=outcome.attempt,
            mutation_token=outcome.mutation_token,
            repair_rule_applied=outcome.repair_rule_applied,
            qc_verdict=verdict,
            qc_severity_max=severity,
            qc_reason=reason,
            qc_suppressed_count=suppressed,
            cost_usd=outcome.cost_usd,
            credits_consumed=outcome.credits_consumed,
            billable=outcome.billable,
            failure_kind=outcome.failure_kind,
            latency_s=outcome.latency_s,
            accepted=outcome.accepted,
            user_regenerated=outcome.user_regenerated,
            **measurements,
        )

    def record(self, outcome: GenerationOutcome) -> LedgerRow:
        """Write the row for one generation. Idempotent on `generation_id`.

        Returns the row that is now in the ledger — the freshly written one, or the existing
        one if this generation was already recorded. Never raises on a duplicate: a retried
        worker must not fail because its predecessor already did the bookkeeping.
        """
        row = self.build_row(outcome)
        written = self._repo.insert(row)
        if self._telemetry is not None:
            attrs = {"model_id": row.model_id, "device_family": row.device_family}
            if written:
                self._telemetry.instruments.count(M.LEDGER_ROWS, 1, attrs)
            else:
                self._telemetry.instruments.count(M.LEDGER_DUPLICATES_SUPPRESSED, 1, attrs)
        if not written:
            existing = self._repo.get(outcome.generation_id)
            if existing is not None:
                return existing
        return row

    def record_provider_error(
        self, outcome: GenerationOutcome, error: ProviderError
    ) -> LedgerRow:
        """Record a generation that failed at the provider.

        A named method rather than a convention, because "remember to also write a ledger row
        when the provider 402s" is precisely the instruction that gets skipped, and a missing
        non-billable row silently inflates the pass rate — the one metric the whole product
        thesis is measured on (`AC-M3-01`).

        **Both fields come from the error, not from the cost.** `error.kind` gives
        `failure_kind` and `error.vendor_charged` gives `billable`, and the second one is why
        this method replaced a version that forced `billable=False` on every failure. A
        `DownloadStalled` **was** billed: the video existed server-side the whole time, so
        writing it as free understates COGS and, worse, tells whoever reads the row that
        regenerating is free when the correct action is to re-fetch (`docs/06 §5.2`).
        """
        billable = error.vendor_charged
        update: dict[str, Any] = {
            "failure_kind": error.kind,
            "billable": billable,
            "accepted": False,
        }
        if not billable:
            update["cost_usd"] = 0.0
            update["credits_consumed"] = 0.0
        return self.record(outcome.model_copy(update=update))


# -- SQL, kept beside the model so the two cannot drift ---------------------- #
#
# The DDL lives here as a string rather than as a migration file: `migrations/` is shared and
# additive-only (`docs/08 §2`), and S12 does not own it. Whoever creates the migration copies
# this statement, and the test suite asserts it matches `LedgerRow`'s fields exactly.

LEDGER_TABLE: Final = "ledger_generation"

LEDGER_DDL: Final = """
CREATE TABLE IF NOT EXISTS ledger_generation (
  ts                  timestamptz NOT NULL,
  generation_id       uuid        NOT NULL PRIMARY KEY,
  tenant_hash         text        NOT NULL,
  project_hash        text        NOT NULL,
  clip_role           text        NOT NULL,
  model_id            text        NOT NULL,
  compiler_id         text        NOT NULL,
  compiler_version    text        NOT NULL,
  resolution          text        NOT NULL,
  duration_s          real        NOT NULL,
  mode                text        NOT NULL,
  device_family       text        NOT NULL,
  occluder_kind       text,
  occluder_entry      text,
  brightness_class    text,
  n_people            integer     NOT NULL DEFAULT 0,
  n_person_actions    integer     NOT NULL DEFAULT 0,
  prompt_token_count  integer     NOT NULL,
  prompt_hash         text        NOT NULL,
  prompt_text         text        NOT NULL,
  payload_prompt_sha256 text,
  payload_body_sha256   text,
  attempt             integer     NOT NULL,
  mutation_token      text,
  repair_rule_applied text,
  qc_verdict          text,
  qc_severity_max     text,
  qc_reason           text,
  qc_suppressed_count integer     NOT NULL DEFAULT 0,
  m_join              real,
  m_brightness        real,
  m_freeze_samples    integer,
  m_mean_motion       real,
  m_dissolve_detected boolean,
  m_coverage_peak     real,
  m_dead_hold_s       real,
  m_lock_variance     real,
  cost_usd            numeric(12,6) NOT NULL DEFAULT 0,
  credits_consumed    numeric(12,3) NOT NULL DEFAULT 0,
  billable            boolean     NOT NULL DEFAULT false,
  failure_kind        text,
  latency_s           real,
  accepted            boolean     NOT NULL DEFAULT false,
  user_regenerated    boolean     NOT NULL DEFAULT false
);
-- Drift detection is "same prompt_hash, same model_id, worse metrics over time"; without
-- this index that query table-scans the largest table in the system (docs/07 §5.4).
CREATE INDEX IF NOT EXISTS ledger_generation_drift_idx
  ON ledger_generation (model_id, prompt_hash, ts);
-- The router reads pass rate per (model, device_family) on every routing decision
-- (docs/06 §4).
CREATE INDEX IF NOT EXISTS ledger_generation_router_idx
  ON ledger_generation (model_id, device_family, attempt, accepted);
-- The join back to transition_spec.compiled_prompt: "show me every outcome produced by these
-- exact words". Without it, answering that means scanning the ledger.
CREATE INDEX IF NOT EXISTS ledger_generation_payload_idx
  ON ledger_generation (payload_prompt_sha256);
"""


def ledger_columns() -> tuple[str, ...]:
    return tuple(LedgerRow.model_fields.keys())


def insert_statement() -> str:
    """Parameterised insert with the exactly-once conflict clause.

    `ON CONFLICT DO NOTHING` rather than an upsert: the row is immutable, so a second arrival
    for the same generation is a duplicate delivery, not new information.
    """
    columns = ledger_columns()
    placeholders = ", ".join(f"%({name})s" for name in columns)
    return (
        f"INSERT INTO {LEDGER_TABLE} ({', '.join(columns)}) "
        f"VALUES ({placeholders}) ON CONFLICT (generation_id) DO NOTHING"
    )


def row_params(row: LedgerRow) -> dict[str, Any]:
    return row.model_dump()


# -- the queries the ledger exists to answer (`docs/07 §5`, `docs/07 §6`) ----- #


def pass_rate(rows: Iterable[LedgerRow], *, first_attempt_only: bool = True) -> float:
    """First-attempt QC pass rate: the master quality metric (`docs/07 §3.2`, target > 65%).

    Computed here rather than only in SQL so the router and the drift check share one
    definition. Two different definitions of the pass rate is how a dashboard and an alert
    end up disagreeing about whether the product is working.
    """
    considered = [r for r in rows if not first_attempt_only or r.attempt == 1]
    if not considered:
        return 0.0
    return sum(1 for r in considered if r.qc_verdict == "pass") / len(considered)


def retry_factor(rows: Iterable[LedgerRow]) -> float:
    """Generations ÷ accepted clips (`docs/07 §3.2`, target < 1.5, reference 1.5-1.8).

    Returns 0.0 when nothing was accepted — not infinity: an alert threshold compared
    against `inf` fires on an empty window, and a quiet hour is not an incident.
    """
    materialised = list(rows)
    accepted = sum(1 for r in materialised if r.accepted)
    if not accepted:
        return 0.0
    return len(materialised) / accepted


def cost_per_accepted_second(rows: Iterable[LedgerRow]) -> float:
    """COGS truth (`docs/07 §3.2`, ~$0.21-0.24/finished second).

    The numerator is **every** generation's cost including rejected attempts; that is the
    point of attempt-based accounting, and using only accepted attempts understates unit
    cost by the whole retry factor.
    """
    materialised = list(rows)
    seconds = sum(r.duration_s for r in materialised if r.accepted)
    if not seconds:
        return 0.0
    return sum(r.cost_usd for r in materialised) / seconds


def pass_rate_by_device_family(rows: Iterable[LedgerRow]) -> dict[str, float]:
    """Feeds the router's quality term (`docs/06 §4`) and the device library's risk columns.
    The reference scorecard was n=1 per device; this is what makes it statistical."""
    buckets: dict[str, list[LedgerRow]] = {}
    for row in rows:
        buckets.setdefault(row.device_family, []).append(row)
    return {family: pass_rate(group) for family, group in buckets.items()}


def repair_rule_success(rows: Iterable[LedgerRow]) -> dict[str, float]:
    """Success rate per repair-ladder rule. A rule near zero is burning credits for nothing
    and should be reordered or removed (`docs/07 §5.2`)."""
    buckets: dict[str, list[LedgerRow]] = {}
    for row in rows:
        if row.repair_rule_applied:
            buckets.setdefault(row.repair_rule_applied, []).append(row)
    return {
        rule: sum(1 for r in group if r.accepted) / len(group) for rule, group in buckets.items()
    }


def taste_gap(rows: Iterable[LedgerRow]) -> float:
    """Share of QC-passing generations the user regenerated anyway (`docs/07 §5.5`).

    This is the frontier for new QC metrics: it is the only number in the system that
    measures where the metrics fail to capture quality, and the only available proxy for
    "is it a good film?" (`docs/10 §6`).
    """
    passed = [r for r in rows if r.qc_verdict == "pass"]
    if not passed:
        return 0.0
    return sum(1 for r in passed if r.user_regenerated) / len(passed)


__all__ = [
    "LEDGER_DDL",
    "LEDGER_TABLE",
    "METRIC_COLUMNS",
    "QC_METRIC_COLUMNS",
    "GenerationOutcome",
    "InMemoryLedgerRepository",
    "LedgerRepository",
    "LedgerRow",
    "LedgerWriter",
    "ModelPayload",
    "cost_per_accepted_second",
    "insert_statement",
    "ledger_columns",
    "pass_rate",
    "pass_rate_by_device_family",
    "repair_rule_success",
    "retry_factor",
    "row_params",
    "taste_gap",
]
