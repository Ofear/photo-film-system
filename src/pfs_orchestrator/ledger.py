"""Credits: the append-only ledger, per-segment reservations, and one row per generation.

Three rules from `docs/03 §1` and `docs/06 §5` that this module exists to make unbreakable:

1. **Never store a mutable balance.** Both balances are folds over the ledger, and there are
   two of them. Generation authorises against `available`, never `settled`, or two concurrent
   jobs both pass the check and oversell.

2. **Reserve per segment, to the ceiling, before the segment's first submit.** Not
   bureaucracy: with chaining, running dry mid-chain means the *rest of the film cannot be
   generated at all* — the reference run hit 402 three times mid-run. And reserve to the
   attempt *ceiling* rather than the expected retry factor (`docs/06 §5.3`), because a user
   holding exactly the expected balance would otherwise stall on the first retry.

3. **Every generation writes exactly one row, billable or not** (AC-M1-09). Outcomes the
   vendor did not charge for — API errors, 402, invalid payloads — still write a
   **zero-credit** row, so attempt counts, first-attempt pass rate and COGS stay measurable.
   If unbilled attempts are simply absent, a systematically low quote becomes invisible, and
   under pass-through pricing that is how a quote turns into churn.

Credits are integers in **milli-credits**. The credit multiplier is a ratio of vendor prices
(2K is 1.6x 768P), so a 7-second 2K clip is 11.2 credits — genuinely fractional. Storing
that as a float would reintroduce exactly the drift `Money`'s minor-units rule exists to
avoid, across the thousands of rows a reconciliation has to add up.
"""

from __future__ import annotations

import itertools
from collections.abc import Iterable
from enum import StrEnum
from typing import Any, Protocol, runtime_checkable

from pydantic import BaseModel, ConfigDict, Field, model_validator

from pfs_contracts.domain.capabilities import Capabilities
from pfs_contracts.domain.enums import FailureKind

from .plan import SegmentPlan

#: Credits are stored as integer thousandths of a credit. See module docstring.
MC = 1000


class LedgerKind(StrEnum):
    """`credit_ledger.kind` (`docs/03 §1`)."""

    GRANT = "grant"
    SUBSCRIPTION_TOPUP = "subscription_topup"
    RESERVE = "reserve"
    RELEASE = "release"
    CONSUME = "consume"
    REFUND = "refund"
    EXPIRY = "expiry"
    ADJUSTMENT = "adjustment"


#: Kinds that move the SETTLED balance. `reserve`/`release` deliberately do not: a
#: reservation is an encumbrance on money the tenant still owns, and folding it into settled
#: would make a released reservation look like a refund in every report.
SETTLING_KINDS: frozenset[LedgerKind] = frozenset(
    {
        LedgerKind.GRANT,
        LedgerKind.SUBSCRIPTION_TOPUP,
        LedgerKind.CONSUME,
        LedgerKind.REFUND,
        LedgerKind.EXPIRY,
        LedgerKind.ADJUSTMENT,
    }
)


class ReservationStatus(StrEnum):
    OPEN = "open"
    CONSUMED = "consumed"
    RELEASED = "released"
    EXPIRED = "expired"


class InsufficientCredits(RuntimeError):
    """Not enough *available* credit to reserve a segment.

    Carries the shortfall because that is what the user is shown (`docs/06 §5.0`: "402
    payment_required with the shortfall") — "insufficient credits" alone is an unactionable
    error message.
    """

    def __init__(self, tenant_id: str, requested_mc: int, available_mc: int) -> None:
        self.tenant_id = tenant_id
        self.requested_mc = requested_mc
        self.available_mc = available_mc
        self.shortfall_mc = requested_mc - available_mc
        super().__init__(
            f"tenant {tenant_id}: needs {requested_mc / MC:.3f} credits, has "
            f"{available_mc / MC:.3f} available; short {self.shortfall_mc / MC:.3f}"
        )


class LedgerEntry(BaseModel):
    """Append-only. Corrections are new `adjustment` rows, never updates to this one."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    id: str
    tenant_id: str
    ts: float
    delta_mc: int
    kind: LedgerKind
    ref_type: str
    ref_id: str
    #: Denormalised settled balance for audit. Recomputable, and the tests recompute it.
    balance_after_mc: int
    note: str = ""


class Reservation(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: str
    tenant_id: str
    job_id: str
    segment_id: str
    reserved_mc: int
    spent_mc: int = 0
    status: ReservationStatus = ReservationStatus.OPEN
    #: Reservations MUST expire, or a crashed job permanently sequesters a tenant's credits
    #: (`docs/03 §1` rule 3).
    expires_at: float = 0.0
    estimate_basis: dict[str, Any] = Field(default_factory=dict)

    @property
    def remaining_mc(self) -> int:
        return max(0, self.reserved_mc - self.spent_mc)

    @property
    def is_open(self) -> bool:
        return self.status is ReservationStatus.OPEN


class GenerationRecord(BaseModel):
    """One row per generation ATTEMPT, whatever the outcome (AC-M1-09).

    The billing rule of `docs/06 §5.2` — *if the vendor charged us, the user is charged* — is
    enforced here as a model invariant rather than left to each call site, with exactly one
    exception: a duplicate caused by our own stall race on a task that could not be
    cancelled. That is the single absorbed cost in the system (`CLAUDE.md` rule 7).
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    id: str
    clip_id: str
    attempt: int
    mutation_token: str
    model_id: str
    resolution: str
    duration_s: int
    external_task_id: str | None = None
    #: Did the VENDOR bill us? Not "did we consider it a success" — `docs/06 §5.2` rule 1:
    #: bill on a confirmed vendor charge, never on our own status guess.
    vendor_charged: bool = False
    #: Credits charged to the USER.
    credits_mc: int = 0
    #: We pay, the user does not. Only ever set for a stall-race duplicate.
    absorbed: bool = False
    failure_kind: FailureKind | None = None
    note: str = ""

    @model_validator(mode="after")
    def _pass_through(self) -> GenerationRecord:
        if self.credits_mc < 0:
            raise ValueError("credits_mc must not be negative; a refund is a ledger row")
        if self.credits_mc and not self.vendor_charged:
            raise ValueError(
                f"generation {self.id}: user charged {self.credits_mc} mc but the vendor did "
                "not charge us. Full pass-through means we never invent a charge (docs/06 §5.2)"
            )
        if self.credits_mc and self.absorbed:
            raise ValueError(
                f"generation {self.id}: an absorbed duplicate is OUR cost. Billing the user "
                "for a clip our stall race generated twice is the one indefensible charge "
                "in the system (docs/06 §5.2)"
            )
        if self.vendor_charged and not self.absorbed and not self.credits_mc:
            raise ValueError(
                f"generation {self.id}: the vendor charged us and this is not an absorbed "
                "duplicate, so the user must be charged. No absorption (docs/06 §5.2)"
            )
        return self


# --------------------------------------------------------------------------- #
# Pricing
# --------------------------------------------------------------------------- #


def clip_credits_mc(caps: Capabilities, resolution: str, duration_s: int) -> int:
    """Credits for ONE generation of this clip.

    `credits = duration_s x credit_multiplier(model, resolution)` (`docs/06 §5.2`), and the
    multiplier is derived from vendor price so routing a clip to a cheaper provider changes
    our cost without changing the user's price.
    """
    return round(duration_s * caps.credit_multiplier(resolution) * MC)


def segment_ceiling_mc(segment: SegmentPlan, caps: Capabilities, retry_budget: int) -> int:
    """What to reserve for a segment: the CEILING, not the expectation (`docs/06 §5.3`).

    `retry_budget` is the per-clip attempt cap the user approved at Gate B (default 2, max
    3). Reserving the expected retry factor instead would leave a user with exactly the
    quoted balance stalled mid-film on their first retry — and a mid-chain stall strands
    every clip after it.
    """
    return sum(
        clip_credits_mc(caps, clip.resolution, clip.duration_s) * retry_budget
        for clip in segment.clips
    )


# --------------------------------------------------------------------------- #
# Port + in-memory implementation
# --------------------------------------------------------------------------- #


@runtime_checkable
class CreditLedger(Protocol):
    """The orchestrator's view of S9's credit engine.

    Declared here as a port rather than imported: S9 owns the real ledger and its tables, and
    the orchestrator must not contain billing logic beyond "reserve before the segment,
    consume per generation, release the remainder".
    """

    def settled_balance_mc(self, tenant_id: str) -> int: ...
    def available_balance_mc(self, tenant_id: str) -> int: ...
    def reserve(
        self,
        *,
        tenant_id: str,
        job_id: str,
        segment_id: str,
        credits_mc: int,
        now: float,
        ttl_s: float,
        estimate_basis: dict[str, Any] | None = None,
    ) -> Reservation: ...
    def consume(self, reservation_id: str, credits_mc: int, *, ref_id: str, now: float) -> None: ...
    def release(self, reservation_id: str, *, now: float) -> int: ...
    def record_generation(self, record: GenerationRecord) -> None: ...
    def open_reservations(self, job_id: str) -> list[Reservation]: ...


class InMemoryCreditLedger:
    """A faithful in-memory ledger. No Postgres is available in this section (`docs/08 §2`
    ownership rules), so persistence sits behind `CreditLedger` and this stands in.

    Faithful specifically in the ways that matter: append-only rows, both balance folds, and
    `available` computed from open reservations so a second reserve cannot oversell what a
    first one already encumbered.
    """

    def __init__(self) -> None:
        self._entries: list[LedgerEntry] = []
        self._reservations: dict[str, Reservation] = {}
        self._generations: list[GenerationRecord] = []
        self._ids = itertools.count(1)

    # -- reads ------------------------------------------------------------- #

    @property
    def entries(self) -> tuple[LedgerEntry, ...]:
        return tuple(self._entries)

    @property
    def generations(self) -> tuple[GenerationRecord, ...]:
        return tuple(self._generations)

    def settled_balance_mc(self, tenant_id: str) -> int:
        return sum(
            e.delta_mc
            for e in self._entries
            if e.tenant_id == tenant_id and e.kind in SETTLING_KINDS
        )

    def encumbered_mc(self, tenant_id: str) -> int:
        return sum(
            r.remaining_mc
            for r in self._reservations.values()
            if r.tenant_id == tenant_id and r.is_open
        )

    def available_balance_mc(self, tenant_id: str) -> int:
        """`settled - sum open reservations`. Generation authorises against THIS."""
        return self.settled_balance_mc(tenant_id) - self.encumbered_mc(tenant_id)

    def reservation(self, reservation_id: str) -> Reservation:
        return self._reservations[reservation_id]

    def open_reservations(self, job_id: str) -> list[Reservation]:
        return [r for r in self._reservations.values() if r.job_id == job_id and r.is_open]

    # -- writes ------------------------------------------------------------ #

    def _append(
        self,
        *,
        tenant_id: str,
        delta_mc: int,
        kind: LedgerKind,
        ref_type: str,
        ref_id: str,
        now: float,
        note: str = "",
    ) -> LedgerEntry:
        entry = LedgerEntry(
            id=f"le-{next(self._ids)}",
            tenant_id=tenant_id,
            ts=now,
            delta_mc=delta_mc,
            kind=kind,
            ref_type=ref_type,
            ref_id=ref_id,
            balance_after_mc=self.settled_balance_mc(tenant_id)
            + (delta_mc if kind in SETTLING_KINDS else 0),
            note=note,
        )
        self._entries.append(entry)
        return entry

    def grant(self, tenant_id: str, credits_mc: int, *, now: float = 0.0, note: str = "") -> None:
        self._append(
            tenant_id=tenant_id,
            delta_mc=credits_mc,
            kind=LedgerKind.GRANT,
            ref_type="tenant",
            ref_id=tenant_id,
            now=now,
            note=note,
        )

    def reserve(
        self,
        *,
        tenant_id: str,
        job_id: str,
        segment_id: str,
        credits_mc: int,
        now: float,
        ttl_s: float,
        estimate_basis: dict[str, Any] | None = None,
    ) -> Reservation:
        available = self.available_balance_mc(tenant_id)
        if available < credits_mc:
            raise InsufficientCredits(tenant_id, credits_mc, available)
        reservation = Reservation(
            id=f"res-{next(self._ids)}",
            tenant_id=tenant_id,
            job_id=job_id,
            segment_id=segment_id,
            reserved_mc=credits_mc,
            expires_at=now + ttl_s,
            estimate_basis=dict(estimate_basis or {}),
        )
        self._reservations[reservation.id] = reservation
        self._append(
            tenant_id=tenant_id,
            delta_mc=-credits_mc,
            kind=LedgerKind.RESERVE,
            ref_type="segment",
            ref_id=segment_id,
            now=now,
        )
        return reservation

    def consume(self, reservation_id: str, credits_mc: int, *, ref_id: str, now: float) -> None:
        reservation = self._reservations[reservation_id]
        if not reservation.is_open:
            raise RuntimeError(
                f"reservation {reservation_id} is {reservation.status.value}; consuming a "
                "closed reservation is how a released remainder gets spent twice"
            )
        if credits_mc > reservation.remaining_mc:
            raise InsufficientCredits(reservation.tenant_id, credits_mc, reservation.remaining_mc)
        reservation.spent_mc += credits_mc
        self._append(
            tenant_id=reservation.tenant_id,
            delta_mc=-credits_mc,
            kind=LedgerKind.CONSUME,
            ref_type="generation",
            ref_id=ref_id,
            now=now,
        )

    def release(self, reservation_id: str, *, now: float) -> int:
        """Close a reservation, returning the released remainder. Idempotent: releasing an
        already-closed reservation is a no-op returning 0, because the pause path and the
        segment-completion path can both reach it."""
        reservation = self._reservations[reservation_id]
        if not reservation.is_open:
            return 0
        remainder = reservation.remaining_mc
        reservation.status = (
            ReservationStatus.CONSUMED if reservation.spent_mc else ReservationStatus.RELEASED
        )
        if remainder:
            self._append(
                tenant_id=reservation.tenant_id,
                delta_mc=remainder,
                kind=LedgerKind.RELEASE,
                ref_type="segment",
                ref_id=reservation.segment_id,
                now=now,
            )
        return remainder

    def expire_due(self, *, now: float) -> list[str]:
        """Release every open reservation past its `expires_at` (`docs/03 §1` rule 3).

        Writes a `release` row, not an `expiry` one, even though the reservation's own status
        becomes `expired`. `expiry` is a SETTLING kind — it is what a lapsed credit *grant*
        writes, and it moves the settled balance. A reservation never debited settled in the
        first place (only `consume` does), so booking its unwind as `expiry` would credit the
        tenant the reserved amount a second time out of thin air.
        """
        expired: list[str] = []
        for reservation in list(self._reservations.values()):
            if reservation.is_open and reservation.expires_at <= now:
                remainder = reservation.remaining_mc
                reservation.status = ReservationStatus.EXPIRED
                if remainder:
                    self._append(
                        tenant_id=reservation.tenant_id,
                        delta_mc=remainder,
                        kind=LedgerKind.RELEASE,
                        ref_type="segment",
                        ref_id=reservation.segment_id,
                        now=now,
                        note="reservation expired; credits must not leak on a crashed job",
                    )
                expired.append(reservation.id)
        return expired

    def record_generation(self, record: GenerationRecord) -> None:
        self._generations.append(record)


def recompute_balances(entries: Iterable[LedgerEntry], tenant_id: str) -> int:
    """Independent re-fold of the settled balance, for tests that must not trust
    `balance_after_mc` — a denormalised column is only an audit aid if something checks it."""
    return sum(e.delta_mc for e in entries if e.tenant_id == tenant_id and e.kind in SETTLING_KINDS)


__all__ = [
    "MC",
    "SETTLING_KINDS",
    "CreditLedger",
    "GenerationRecord",
    "InMemoryCreditLedger",
    "InsufficientCredits",
    "LedgerEntry",
    "LedgerKind",
    "Reservation",
    "ReservationStatus",
    "clip_credits_mc",
    "recompute_balances",
    "segment_ceiling_mc",
]
