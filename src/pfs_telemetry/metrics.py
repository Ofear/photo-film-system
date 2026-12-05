"""Metric instruments — the named series every dashboard and alert reads.

The names here are the contract between `dashboards.py` and the emitting sections, so they
are declared once, in `METRIC_NAMES`, and `dashboards.validate_all()` fails if a panel
references a series nobody emits. That check is the whole reason this module exists as data
and not as scattered `meter.create_counter(...)` calls: dashboards-as-code that reference
misspelled metrics validate fine and render empty.

Metric selection follows `docs/07 §3`: RED plus saturation for services, and the pipeline
quality metrics that actually predict margin (first-attempt pass rate, retry factor).
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any, Final

if TYPE_CHECKING:  # pragma: no cover - typing only
    from opentelemetry.metrics import Meter


class M:
    """Canonical metric names."""

    # -- service health (RED + saturation), docs/07 §3.1 -------------------- #
    REQUESTS = "pfs.requests"
    REQUEST_DURATION = "pfs.request.duration_s"
    STAGE_DURATION = "pfs.stage.duration_s"
    STAGE_ERRORS = "pfs.stage.errors"
    QUEUE_DEPTH = "pfs.queue.depth"
    QUEUE_OLDEST_READY_AGE = "pfs.queue.oldest_ready_age_s"
    WORKERS = "pfs.workers.count"
    DB_POOL_IN_USE = "pfs.db.pool_in_use"
    #: Queue messages that arrived with no W3C context. Non-zero means traces are
    #: fragmenting at a process boundary, which looks like "telemetry is fine" on every
    #: other panel — each fragment is a healthy-looking short trace.
    TRACE_CONTEXT_MISSING = "pfs.trace.context_missing"

    # -- generation & provider --------------------------------------------- #
    GENERATIONS = "pfs.generations"
    GENERATION_LATENCY = "pfs.generation.latency_s"
    GENERATION_COST_USD = "pfs.generation.cost_usd"
    CREDITS_CONSUMED = "pfs.credits.consumed"
    PROVIDER_ERRORS = "pfs.provider.errors"
    PROVIDER_STALLS = "pfs.provider.stalls"
    PROVIDER_BALANCE_USD = "pfs.provider.balance_usd"

    # -- the ledger itself, docs/07 §5 ------------------------------------- #
    LEDGER_ROWS = "pfs.ledger.rows"
    #: Non-zero means a stage retried past its idempotency boundary — the stall-race the
    #: platform absorbs (`CLAUDE.md` rule 7). Silent otherwise.
    LEDGER_DUPLICATES_SUPPRESSED = "pfs.ledger.duplicates_suppressed"

    # -- pipeline quality, docs/07 §3.2 ------------------------------------ #
    QC_VERDICTS = "pfs.qc.verdicts"
    QC_FIRST_ATTEMPT_PASS = "pfs.qc.first_attempt_pass"
    REPAIRS = "pfs.repair.attempts"
    REPAIR_SUCCESSES = "pfs.repair.successes"
    ESCALATIONS = "pfs.clip.escalations"
    DISSOLVE_DETECTED = "pfs.qc.dissolve_detected"
    FREEZE_FRACTION = "pfs.qc.freeze_fraction"
    JOIN_SCORE = "pfs.qc.join_score"

    # -- product & business, docs/07 §3.3 ---------------------------------- #
    FUNNEL_STEPS = "pfs.funnel.steps"
    JOBS_AWAITING_INPUT_AGE_DAYS = "pfs.job.awaiting_input_age_days"
    FILMS_DELIVERED = "pfs.films.delivered"
    FILM_COST_USD = "pfs.film.cost_usd"
    TIME_TO_FIRST_DRAFT = "pfs.film.time_to_first_draft_s"
    TIME_TO_FINAL = "pfs.film.time_to_final_s"

    # -- safety & compliance, docs/07 §3.4 --------------------------------- #
    POLICY_FLAGS = "pfs.policy.flags"
    POLICY_OVERRIDES = "pfs.policy.overrides"
    INVARIANT_BLOCKS = "pfs.policy.invariant_blocks"
    OUTPUT_SAFETY_CATCHES = "pfs.policy.output_safety_catches"
    DELETION_REQUESTS = "pfs.privacy.deletion_requests"
    DELETION_LATENCY_S = "pfs.privacy.deletion_latency_s"


#: Every series this platform emits. `dashboards.validate_all()` checks panels against it.
METRIC_NAMES: Final[frozenset[str]] = frozenset(
    v for k, v in vars(M).items() if not k.startswith("_") and isinstance(v, str)
)


class Instruments:
    """Lazily-created OTel instruments, keyed by name.

    Lazy because a worker process should not pay for — or export empty series for — the
    ~30 instruments belonging to services it isn't. The registry keeps the *names* global
    while the instruments stay local to whoever emits them.
    """

    def __init__(self, meter: Meter) -> None:
        self._meter = meter
        self._counters: dict[str, Any] = {}
        self._histograms: dict[str, Any] = {}
        self._gauges: dict[str, Any] = {}

    # -- primitives --------------------------------------------------------- #

    def count(self, name: str, value: int = 1, attrs: dict[str, Any] | None = None) -> None:
        if name not in METRIC_NAMES:
            raise ValueError(f"unknown metric {name!r}; declare it in pfs_telemetry.metrics.M")
        if name not in self._counters:
            self._counters[name] = self._meter.create_counter(name)
        self._counters[name].add(value, attrs or {})

    def observe(self, name: str, value: float, attrs: dict[str, Any] | None = None) -> None:
        """Record a distribution sample. Latencies, costs and QC scores are distributions —
        recording their mean is how a p99 problem hides behind a healthy average."""
        if name not in METRIC_NAMES:
            raise ValueError(f"unknown metric {name!r}; declare it in pfs_telemetry.metrics.M")
        if name not in self._histograms:
            self._histograms[name] = self._meter.create_histogram(name)
        self._histograms[name].record(value, attrs or {})

    def gauge(self, name: str, value: float, attrs: dict[str, Any] | None = None) -> None:
        if name not in METRIC_NAMES:
            raise ValueError(f"unknown metric {name!r}; declare it in pfs_telemetry.metrics.M")
        if name not in self._gauges:
            self._gauges[name] = self._meter.create_gauge(name)
        self._gauges[name].set(value, attrs or {})

    # -- named helpers, so sections don't re-derive the attribute sets ------ #

    def record_stage(
        self, stage: str, seconds: float, attrs: dict[str, Any], *, failed: bool = False
    ) -> None:
        self.observe(M.STAGE_DURATION, seconds, attrs)
        if failed:
            self.count(M.STAGE_ERRORS, 1, attrs)

    def record_generation(
        self,
        *,
        attrs: dict[str, Any],
        latency_s: float,
        cost_usd: float,
        credits: float,
        billable: bool,
    ) -> None:
        """One call per generation attempt, billable or not.

        Non-billable attempts are counted too: attempt counts, pass rates and COGS all
        become wrong if a 402 or an API error is invisible (`docs/03 §1`, billing rule 4).
        """
        self.count(M.GENERATIONS, 1, {**attrs, "billable": billable})
        self.observe(M.GENERATION_LATENCY, latency_s, attrs)
        self.observe(M.GENERATION_COST_USD, cost_usd, attrs)
        if credits:
            self.count(M.CREDITS_CONSUMED, int(credits), attrs)

    def record_qc(
        self, *, verdict: str, attempt: int, attrs: dict[str, Any], passed: bool
    ) -> None:
        self.count(M.QC_VERDICTS, 1, {**attrs, "qc_verdict": verdict})
        if attempt == 1:
            # The master quality metric (`docs/07 §3.2`): it drives the retry factor and
            # therefore the margin, and its collapse is the highest-severity silent failure.
            self.count(M.QC_FIRST_ATTEMPT_PASS, 1 if passed else 0, attrs)

    def observe_queue(self, topic: str, *, depth: int, oldest_ready_age_s: float) -> None:
        self.gauge(M.QUEUE_DEPTH, depth, {"queue.topic": topic})
        self.gauge(M.QUEUE_OLDEST_READY_AGE, oldest_ready_age_s, {"queue.topic": topic})

    def observe_provider_balance(self, provider_id: str, balance_usd: float) -> None:
        self.gauge(M.PROVIDER_BALANCE_USD, balance_usd, {"provider_id": provider_id})

    def record_funnel_step(self, step: str, attrs: dict[str, Any] | None = None) -> None:
        self.count(M.FUNNEL_STEPS, 1, {**(attrs or {}), "funnel.step": step})


#: The funnel from `docs/07 §3.3`. Ordered, because per-stage drop-off is the roadmap input
#: and an unordered set cannot express drop-off.
FUNNEL_STEPS: Final[tuple[str, ...]] = (
    "project_created",
    "photos_uploaded",
    "gate_a_approved",
    "gate_b_approved",
    "generation_started",
    "film_delivered",
    "downloaded",
    "shared",
)


__all__ = ["FUNNEL_STEPS", "METRIC_NAMES", "Instruments", "M"]
