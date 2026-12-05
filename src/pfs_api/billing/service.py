"""The credit service: reserve, release, consume, refund — and the two folds.

Everything the billing rules in `docs/06 §5` require, in one place, with the invariants stated as
code rather than as comments:

* **Both balances are folds** (`docs/03 §1`). Nothing here stores a balance; `balances()` folds it
  every time. `balance_after` on a row is a denormalisation for audit and is asserted against the
  fold in tests, never trusted by logic.
* **Authorisation reads `available`**, so two concurrent jobs cannot both pass (`docs/03 §1`).
* **Every attempt is metered** (`docs/06 §5.1`) and **billing is full pass-through** (`§5.2`): if
  the vendor billed us, the user is billed — QC-rejected attempts, policy-blocked outputs and
  user-requested regenerations included.
* **`consume()` cannot fail.** It records a charge the vendor has already made. Refusing to record
  it would not un-bill us; it would only hide the loss. The user's protection is the cap approved
  at Gate B and the reservation ceiling, not a refusal after the money is spent.
* **Unbilled attempts still get a row**, at zero credits (`§5.3`), so attempt counts and
  first-attempt pass rate stay measurable in BI.
* **One absorbed cost exists**: a duplicate caused by our own stall-race on a `running` task that
  MiniMax cannot cancel (`§5.2`). It is a `refund` row with a fixed note, not a branch in the
  billing rule.
* **Reservations expire** so a crashed job cannot sequester credits forever (`docs/03 §1` rule 3).
"""

from __future__ import annotations

import threading
from dataclasses import dataclass
from datetime import timedelta
from typing import Any

from ..clock import Clock
from ..errors import INSUFFICIENT_CREDITS, NO_SUBSCRIPTION, Conflict, NotFound, PaymentRequired
from ..identity import Role, TenantScope
from ..ids import IdFactory
from .ledger import (
    RESERVATION_KINDS,
    RESERVATION_REF,
    Balances,
    LedgerKind,
    LedgerRow,
    available_balance,
    settled_balance,
)
from .repository import LedgerRepo, ReservationRepo, SubscriptionRepo
from .reservations import DEFAULT_RESERVATION_TTL_S, Reservation, ReservationStatus
from .subscriptions import PLANS, Subscription, SubscriptionStatus

#: The note on the one cost we absorb. Fixed string so BI can count it.
ABSORBED_STALL_NOTE = "absorbed: stall-race duplicate on a running task"


@dataclass(frozen=True)
class SpendSummary:
    """Live spend for one job, as `GET /jobs/{jobId}` reports it."""

    credits_consumed: int
    credits_reserved: int
    ceiling_credits: int


class CreditService:
    """All credit mutations, serialised.

    The lock is the anti-oversell mechanism. Every method that reads a balance and then writes
    based on it holds it for the whole read-then-write, which is exactly what a `SELECT … FOR
    UPDATE` on the tenant's billing row does in Postgres. Splitting the check from the write is
    the bug this class exists to prevent, so the composite operations are single methods
    (`authorize_and_reserve`) rather than something a route can get wrong.
    """

    def __init__(
        self,
        *,
        ledger: LedgerRepo,
        reservations: ReservationRepo,
        subscriptions: SubscriptionRepo,
        clock: Clock,
        ids: IdFactory,
    ) -> None:
        self._ledger = ledger
        self._reservations = reservations
        self._subscriptions = subscriptions
        self._clock = clock
        self._ids = ids
        self._lock = threading.RLock()

    # -- folds ------------------------------------------------------------ #

    def balances(self, scope: TenantScope) -> Balances:
        """Fold both balances. Expired reservations are swept first, so `available` never
        under-reports because a worker died."""
        with self._lock:
            self._sweep_expired_locked(scope)
            rows = self._ledger.rows(scope)
            open_total = sum(r.remaining for r in self._reservations.open_for_tenant(scope))
            return Balances(
                settled=settled_balance(rows),
                available=available_balance(rows, open_total),
                open_reservations=open_total,
            )

    def ledger_rows(self, scope: TenantScope, limit: int = 50) -> list[LedgerRow]:
        with self._lock:
            return self._ledger.recent(scope, limit)

    # -- subscriptions ---------------------------------------------------- #

    def subscription(self, scope: TenantScope) -> Subscription | None:
        with self._lock:
            return self._subscriptions.get(scope)

    def subscribe(
        self, scope: TenantScope, plan_id: str, *, grant_allowance: bool = True
    ) -> Subscription:
        if plan_id not in PLANS:
            raise NotFound("plan", plan_id)
        with self._lock:
            now = self._clock.now()
            sub = Subscription(tenant_id=scope.tenant_id, plan_id=plan_id)
            sub.advance_period(now)
            self._subscriptions.put(sub)
            if grant_allowance:
                self._append_locked(
                    scope,
                    delta=sub.monthly_allowance,
                    kind=LedgerKind.SUBSCRIPTION_TOPUP,
                    ref_type="subscription",
                    ref_id=plan_id,
                    note=f"{sub.plan.name} allowance",
                )
            return sub

    def renew(self, scope: TenantScope) -> Subscription:
        """Grant the next period's allowance. The only way credits enter on a subscription."""
        with self._lock:
            sub = self._subscriptions.get(scope)
            if sub is None:
                raise NotFound("subscription", scope.tenant_id)
            sub.status = SubscriptionStatus.ACTIVE
            sub.advance_period(self._clock.now())
            row = self._append_locked(
                scope,
                delta=sub.monthly_allowance,
                kind=LedgerKind.SUBSCRIPTION_TOPUP,
                ref_type="subscription",
                ref_id=sub.plan_id,
                note="renewal",
            )
            sub.topups.append(row.id)
            self._subscriptions.put(sub)
            return sub

    def renew_due(self) -> list[Subscription]:
        """Renew every active subscription whose period has ended.

        The batch a billing cron calls. It exists here rather than in a script because renewal is a
        ledger write, and every ledger write in this system goes through one lock.
        """
        now = self._clock.now()
        renewed: list[Subscription] = []
        with self._lock:
            for sub in list(self._subscriptions.all()):
                if sub.status is not SubscriptionStatus.ACTIVE:
                    continue
                if sub.renews_at is not None and sub.renews_at <= now:
                    renewed.append(self.renew(TenantScope(tenant_id=sub.tenant_id)))
        return renewed

    def cancel_subscription(self, scope: TenantScope) -> Subscription:
        with self._lock:
            sub = self._subscriptions.get(scope)
            if sub is None:
                raise NotFound("subscription", scope.tenant_id)
            sub.status = SubscriptionStatus.CANCELLED
            sub.cancelled_at = self._clock.now()
            return self._subscriptions.put(sub)

    def has_active_subscription(self, scope: TenantScope) -> bool:
        with self._lock:
            sub = self._subscriptions.get(scope)
            return sub is not None and sub.is_active_at(self._clock.now())

    # -- credits in -------------------------------------------------------- #

    def grant(self, scope: TenantScope, credits: int, *, note: str = "") -> LedgerRow:
        if credits <= 0:
            raise ValueError("a grant must be positive; use expire() or adjust() to remove credits")
        with self._lock:
            return self._append_locked(
                scope,
                delta=credits,
                kind=LedgerKind.GRANT,
                ref_type="grant",
                ref_id=self._ids.next("grt"),
                note=note,
            )

    def expire_credits(self, scope: TenantScope, credits: int, *, note: str = "") -> LedgerRow:
        """Unused credits lapsing. Negative, settled — never a reservation release."""
        if credits <= 0:
            raise ValueError("credits to expire must be positive")
        with self._lock:
            return self._append_locked(
                scope,
                delta=-credits,
                kind=LedgerKind.EXPIRY,
                ref_type="expiry",
                ref_id=self._ids.next("exp"),
                note=note,
            )

    def goodwill_adjustment(
        self, scope: TenantScope, credits: int, *, actor_role: Role, note: str
    ) -> LedgerRow:
        """Support's escape hatch (`docs/06 §5.2`, support note).

        A policy-blocked generation is charged — the rule has no exception — so the pressure has
        to go somewhere. It goes here: an `adjustment` row a human decided on, which keeps the
        billing engine free of a special case it would otherwise carry forever.
        """
        if actor_role is not Role.SUPPORT:
            raise Conflict("goodwill adjustments require the support role")
        if not note:
            raise ValueError("a goodwill adjustment must carry a reason")
        with self._lock:
            return self._append_locked(
                scope,
                delta=credits,
                kind=LedgerKind.ADJUSTMENT,
                ref_type="goodwill",
                ref_id=self._ids.next("adj"),
                note=note,
            )

    def record_escalation_resolution(
        self,
        scope: TenantScope,
        *,
        resolution_id: str,
        job_id: str,
        clip_id: str,
        decision: str,
        actor: str,
        justification: str = "",
    ) -> LedgerRow:
        """A **zero-credit** audit row for a human's decision on an escalated clip.

        Free, and the row is the point. `accept_as_is` is a person overriding a machine verdict, so
        the ledger is where that judgement becomes attributable — the same reason a Gate A policy
        override is recorded with its actor. Written as an `adjustment` of 0 rather than a `consume`
        because nothing was generated: a `consume` row, even at zero, would inflate the attempt
        counts that quote accuracy (AC-M2-04) is measured from.

        `delta=0` means neither balance moves and no reservation is created or touched, which is the
        contract's promise for this operation.
        """
        with self._lock:
            return self._append_locked(
                scope,
                delta=0,
                kind=LedgerKind.ADJUSTMENT,
                ref_type="escalation",
                ref_id=resolution_id,
                note=(
                    f"escalation {decision} on {clip_id}"
                    + (f": {justification}" if justification else "")
                ),
                job_id=job_id,
                meta={
                    "billable": False,
                    "decision": decision,
                    "clip_id": clip_id,
                    "actor": actor,
                    "justification": justification,
                },
            )

    # -- the entitlement gate ---------------------------------------------- #

    def authorize(self, scope: TenantScope, required_credits: int) -> Balances:
        """Enforcement point one (`docs/06 §5.0`): active subscription **and** balance.

        Raises `PaymentRequired` carrying the shortfall. Returns the balances it authorised
        against so a caller can report them without a second, racy read.
        """
        with self._lock:
            balances = self.balances(scope)
            if not self.has_active_subscription(scope):
                raise PaymentRequired(
                    NO_SUBSCRIPTION,
                    required_credits=required_credits,
                    available_credits=balances.available,
                )
            if balances.available < required_credits:
                raise PaymentRequired(
                    INSUFFICIENT_CREDITS,
                    required_credits=required_credits,
                    available_credits=balances.available,
                )
            return balances

    def authorize_and_reserve(
        self,
        scope: TenantScope,
        *,
        required_credits: int,
        reserve_credits: int,
        job_id: str,
        segment_id: str,
        estimate_basis: dict[str, Any] | None = None,
        ttl_s: int = DEFAULT_RESERVATION_TTL_S,
    ) -> Reservation:
        """Check the whole-film requirement and take the reservation in **one** critical section.

        Two concurrent submissions with enough balance for one must not both succeed. That can
        only be guaranteed if the check and the reservation are atomic — the reason this is a
        single method and not two calls a route composes.
        """
        with self._lock:
            self.authorize(scope, required_credits)
            return self._reserve_locked(
                scope,
                credits=reserve_credits,
                job_id=job_id,
                segment_id=segment_id,
                estimate_basis=estimate_basis or {},
                ttl_s=ttl_s,
            )

    # -- reserve / release / consume / refund ------------------------------ #

    def reserve(
        self,
        scope: TenantScope,
        *,
        credits: int,
        job_id: str,
        segment_id: str,
        estimate_basis: dict[str, Any] | None = None,
        ttl_s: int = DEFAULT_RESERVATION_TTL_S,
    ) -> Reservation:
        """Reserve a segment's ceiling. Called per segment by the orchestrator (`docs/06 §5.0`)."""
        with self._lock:
            return self._reserve_locked(
                scope,
                credits=credits,
                job_id=job_id,
                segment_id=segment_id,
                estimate_basis=estimate_basis or {},
                ttl_s=ttl_s,
            )

    def release(self, scope: TenantScope, reservation_id: str, *, note: str = "") -> Reservation:
        """Release the unused remainder. Idempotent: releasing a closed reservation is a no-op.

        Idempotency matters because the orchestrator retries steps; a release that double-credited
        on retry would be a free-credit generator.
        """
        with self._lock:
            reservation = self._require_reservation(scope, reservation_id)
            if not reservation.is_open:
                return reservation
            remainder = reservation.remaining
            reservation.status = (
                ReservationStatus.CONSUMED
                if reservation.credits_consumed
                else ReservationStatus.RELEASED
            )
            self._reservations.put(reservation)
            if remainder:
                self._append_locked(
                    scope,
                    delta=remainder,
                    kind=LedgerKind.RELEASE,
                    ref_type=RESERVATION_REF,
                    ref_id=reservation.id,
                    note=note or "unused remainder",
                    job_id=reservation.job_id,
                )
            return reservation

    def release_job(self, scope: TenantScope, job_id: str, *, note: str = "") -> int:
        """Release every open reservation for a job. Used on cancel and on failure."""
        with self._lock:
            released = 0
            for reservation in self._reservations.for_job(scope, job_id):
                if reservation.is_open:
                    released += reservation.remaining
                    self.release(scope, reservation.id, note=note or "job cancelled")
            return released

    def consume(
        self,
        scope: TenantScope,
        *,
        credits: int,
        generation_id: str,
        reservation_id: str | None = None,
        job_id: str | None = None,
        note: str = "",
        meta: dict[str, Any] | None = None,
    ) -> LedgerRow:
        """Record a **billable** generation. Never raises on insufficient balance.

        Full pass-through means this is a record of a charge that already happened at the vendor.
        A negative settled balance is a real state (a pathological clip against a stale ceiling),
        and the orchestrator's response is to pause the job — not to pretend the charge did not
        occur.
        """
        if credits < 0:
            raise ValueError("consume takes a positive credit amount; use refund() to give back")
        with self._lock:
            reservation: Reservation | None = None
            if reservation_id is not None:
                reservation = self._require_reservation(scope, reservation_id)
                job_id = job_id or reservation.job_id
            row_meta = dict(meta or {})
            if reservation is not None:
                row_meta["reservation_id"] = reservation.id
                reservation.credits_consumed += credits
                self._reservations.put(reservation)
            return self._append_locked(
                scope,
                delta=-credits,
                kind=LedgerKind.CONSUME,
                ref_type="generation",
                ref_id=generation_id,
                note=note,
                job_id=job_id,
                meta=row_meta,
            )

    def record_unbilled_generation(
        self,
        scope: TenantScope,
        *,
        generation_id: str,
        failure_kind: str,
        job_id: str | None = None,
    ) -> LedgerRow:
        """A zero-credit generation row (`docs/06 §5.3`).

        The vendor did not bill us — API error, 402, invalid payload — so nothing is passed
        through. The row is still written: if unbilled attempts are invisible, attempt counts and
        first-attempt pass rate are wrong, and quote accuracy (AC-M2-04) silently rots.
        """
        with self._lock:
            return self._append_locked(
                scope,
                delta=0,
                kind=LedgerKind.CONSUME,
                ref_type="generation",
                ref_id=generation_id,
                note=f"unbilled: {failure_kind}",
                job_id=job_id,
                meta={"billable": False, "failure_kind": failure_kind},
            )

    def refund(
        self,
        scope: TenantScope,
        *,
        credits: int,
        generation_id: str,
        note: str,
        job_id: str | None = None,
    ) -> LedgerRow:
        if credits <= 0:
            raise ValueError("a refund must be positive")
        with self._lock:
            return self._append_locked(
                scope,
                delta=credits,
                kind=LedgerKind.REFUND,
                ref_type="generation",
                ref_id=generation_id,
                note=note,
                job_id=job_id,
            )

    def absorb_stall_duplicate(
        self, scope: TenantScope, *, credits: int, generation_id: str, job_id: str | None = None
    ) -> LedgerRow:
        """The single cost we absorb (`docs/06 §5.2`).

        A `running` MiniMax task cannot be cancelled, so racing a resubmission after a long stall
        can produce two paid generations for one clip. The user did not choose that and cannot
        avoid it, so we eat the duplicate — as a `refund` row with a fixed note, keeping the
        billing rule itself exception-free.
        """
        return self.refund(
            scope,
            credits=credits,
            generation_id=generation_id,
            note=ABSORBED_STALL_NOTE,
            job_id=job_id,
        )

    # -- expiry ------------------------------------------------------------ #

    def sweep_expired(self, scope: TenantScope | None = None) -> list[Reservation]:
        """Release reservations whose TTL has passed.

        This is what makes a crashed worker survivable: nothing else in the system knows that the
        job holding those credits is never coming back.
        """
        with self._lock:
            if scope is not None:
                return self._sweep_expired_locked(scope)
            swept: list[Reservation] = []
            now = self._clock.now()
            for reservation in list(self._reservations.all_open()):
                if reservation.is_expired_at(now):
                    swept.extend(
                        self._sweep_expired_locked(TenantScope(tenant_id=reservation.tenant_id))
                    )
            return swept

    # -- per-job spend ----------------------------------------------------- #

    def job_spend(self, scope: TenantScope, job_id: str, *, ceiling_credits: int) -> SpendSummary:
        with self._lock:
            rows = self._ledger.rows(scope)
            consumed = -sum(
                r.delta_credits
                for r in rows
                if r.job_id == job_id and r.kind in {LedgerKind.CONSUME, LedgerKind.REFUND}
            )
            reserved = sum(
                r.remaining for r in self._reservations.for_job(scope, job_id) if r.is_open
            )
            return SpendSummary(
                credits_consumed=consumed,
                credits_reserved=reserved,
                ceiling_credits=ceiling_credits,
            )

    def reservations_for_job(self, scope: TenantScope, job_id: str) -> list[Reservation]:
        with self._lock:
            return self._reservations.for_job(scope, job_id)

    # -- internals (all callers already hold the lock) --------------------- #

    def _require_reservation(self, scope: TenantScope, reservation_id: str) -> Reservation:
        reservation = self._reservations.get(scope, reservation_id)
        if reservation is None:
            raise NotFound("reservation", reservation_id)
        return reservation

    def _reserve_locked(
        self,
        scope: TenantScope,
        *,
        credits: int,
        job_id: str,
        segment_id: str,
        estimate_basis: dict[str, Any],
        ttl_s: int,
    ) -> Reservation:
        if credits <= 0:
            raise ValueError("a reservation must be positive")
        balances = self.balances(scope)
        if balances.available < credits:
            raise PaymentRequired(
                INSUFFICIENT_CREDITS,
                required_credits=credits,
                available_credits=balances.available,
            )
        now = self._clock.now()
        reservation = Reservation(
            id=self._ids.next("res"),
            tenant_id=scope.tenant_id,
            job_id=job_id,
            segment_id=segment_id,
            credits_reserved=credits,
            estimate_basis=estimate_basis,
            expires_at=now + timedelta(seconds=ttl_s),
            created_at=now,
        )
        self._reservations.put(reservation)
        self._append_locked(
            scope,
            delta=-credits,
            kind=LedgerKind.RESERVE,
            ref_type=RESERVATION_REF,
            ref_id=reservation.id,
            note=f"segment {segment_id}",
            job_id=job_id,
            meta={"segment_id": segment_id},
        )
        return reservation

    def _sweep_expired_locked(self, scope: TenantScope) -> list[Reservation]:
        now = self._clock.now()
        swept: list[Reservation] = []
        for reservation in list(self._reservations.open_for_tenant(scope)):
            if not reservation.is_expired_at(now):
                continue
            remainder = reservation.remaining
            reservation.status = ReservationStatus.EXPIRED
            self._reservations.put(reservation)
            if remainder:
                self._append_locked(
                    scope,
                    delta=remainder,
                    kind=LedgerKind.RELEASE,
                    ref_type=RESERVATION_REF,
                    ref_id=reservation.id,
                    note="reservation expired",
                    job_id=reservation.job_id,
                )
            swept.append(reservation)
        return swept

    def _append_locked(
        self,
        scope: TenantScope,
        *,
        delta: int,
        kind: LedgerKind,
        ref_type: str,
        ref_id: str,
        note: str = "",
        job_id: str | None = None,
        meta: dict[str, Any] | None = None,
    ) -> LedgerRow:
        """Append one row, stamping `balance_after` with the *available* balance after it.

        Computed from the folds rather than carried forward, so a denormalisation bug cannot
        compound: every row's stamp is independently reproducible from the rows before it.

        **Callers must have already applied their reservation change** — created it, incremented
        `credits_consumed`, or closed it — because this reads the reservation records as they stand.
        Every caller does, and doing it the other way round is what produced a double-counted
        reservation the first time.
        """
        rows = self._ledger.rows(scope)
        open_total = sum(r.remaining for r in self._reservations.open_for_tenant(scope))
        settled = settled_balance(rows) + (
            delta if kind not in RESERVATION_KINDS else 0
        )
        row = LedgerRow(
            id=self._ids.next("led"),
            tenant_id=scope.tenant_id,
            ts=self._clock.now(),
            delta_credits=delta,
            kind=kind,
            ref_type=ref_type,
            ref_id=ref_id,
            balance_after=settled - open_total,
            note=note,
            job_id=job_id,
            meta=dict(meta or {}),
        )
        return self._ledger.append(row)
