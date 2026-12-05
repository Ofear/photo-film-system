"""Postgres implementations of the three billing ports.

`credit_ledger`, `credit_reservation` and `subscription` are all from `0001`, so these three are
the only repositories in this section that needed no new table — the money model was the part of
the migration that had been thought through.

**Where the transaction is, and where it is not.** `CreditService` holds one `threading.RLock`
across the read-then-insert that authorises a reservation, and that lock is the anti-oversell
mechanism (`billing/repository.py`). It still is here, and the parallel-request test still passes
against these repositories — but a `threading.RLock` is process-local. Two API *processes* against
one database would each pass the check and oversell. The real fix is the `SELECT … FOR UPDATE` on
the tenant's `subscription` row that `0002`'s closing comment sketches, and it belongs in
`CreditService` where the invariant lives, not scattered across these three classes. It is not done
here, and the limit is stated rather than implied.
"""

from __future__ import annotations

from typing import Any

from psycopg.types.json import Jsonb

from ..db import Database
from ..identity import TenantScope
from .ledger import LedgerKind, LedgerRow
from .reservations import Reservation, ReservationStatus
from .subscriptions import Subscription, SubscriptionStatus


class _Repo:
    def __init__(self, db: Database) -> None:
        self.db = db


class PostgresLedgerRepo(_Repo):
    """`credit_ledger` (0001), ordered by the `seq` column 0005 added.

    Genuinely append-only, and enforced three ways: `0001`'s `DO INSTEAD NOTHING` rules, `0002`
    granting SELECT and INSERT and no UPDATE, and there being no `update` method to call. A
    correction is a new `adjustment` row (`docs/03 §1` rule 5).

    Ordering had to become a column. `recent()` is the reverse of insertion order and is what a
    human reads in a dispute; `ts` cannot supply it because the suite's clock is fixed and a
    reserve/consume pair lands on the same microsecond, and `id` cannot because `grt`, `adj` and
    `exp` rows are minted from separate counters.
    """

    _COLUMNS = (
        "id, tenant_id, ts, delta_credits, kind, ref_type, ref_id, balance_after, note, "
        "job_id, meta"
    )

    def append(self, row: LedgerRow) -> LedgerRow:
        with self.db.scoped(TenantScope(tenant_id=row.tenant_id)) as cur:
            cur.execute(
                """
                INSERT INTO credit_ledger
                    (id, tenant_id, ts, delta_credits, kind, ref_type, ref_id, balance_after,
                     note, job_id, meta)
                VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
                """,
                (
                    row.id,
                    row.tenant_id,
                    row.ts,
                    row.delta_credits,
                    row.kind.value,
                    row.ref_type,
                    row.ref_id,
                    row.balance_after,
                    row.note,
                    row.job_id,
                    Jsonb(row.meta),
                ),
            )
        return row

    def rows(self, scope: TenantScope) -> list[LedgerRow]:
        with self.db.scoped(scope) as cur:
            cur.execute(
                f"SELECT {self._COLUMNS} FROM credit_ledger WHERE tenant_id = %s ORDER BY seq",
                (scope.tenant_id,),
            )
            found = cur.fetchall()
        return [self._record(r) for r in found]

    def recent(self, scope: TenantScope, limit: int) -> list[LedgerRow]:
        with self.db.scoped(scope) as cur:
            cur.execute(
                f"""
                SELECT {self._COLUMNS} FROM credit_ledger
                WHERE tenant_id = %s ORDER BY seq DESC LIMIT %s
                """,
                (scope.tenant_id, limit),
            )
            found = cur.fetchall()
        return [self._record(r) for r in found]

    @staticmethod
    def _record(row: tuple[Any, ...]) -> LedgerRow:
        return LedgerRow(
            id=row[0],
            tenant_id=row[1],
            ts=row[2],
            delta_credits=row[3],
            kind=LedgerKind(row[4]),
            ref_type=row[5],
            ref_id=row[6],
            balance_after=row[7],
            note=row[8],
            job_id=row[9],
            meta=dict(row[10] or {}),
        )


class PostgresReservationRepo(_Repo):
    """`credit_reservation` (0001).

    `all_open()` takes no scope, which is the one method here RLS cannot serve. It exists for the
    expiry sweep — a crashed job must not sequester a tenant's credits forever (`docs/03 §1` rule
    3) — and a sweep is by definition cross-tenant. Connected as the owner it returns every open
    reservation, as it must. Connected as `pfs_app` it returns **only the current scope's**, so the
    sweep must run under a role with `BYPASSRLS`, or be driven one tenant at a time. Neither
    `0002` nor `0004` provides such a role; that gap is real and reported rather than papered over
    with a policy that would also widen every route.
    """

    _COLUMNS = (
        "id, tenant_id, job_id, segment_id, credits_reserved, credits_consumed, estimate_basis, "
        "status, expires_at, created_at"
    )

    def put(self, reservation: Reservation) -> Reservation:
        with self.db.scoped(TenantScope(tenant_id=reservation.tenant_id)) as cur:
            cur.execute(
                """
                INSERT INTO credit_reservation
                    (id, tenant_id, job_id, segment_id, credits_reserved, credits_consumed,
                     estimate_basis, status, expires_at, created_at)
                VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
                ON CONFLICT (id) DO UPDATE SET
                    credits_reserved = EXCLUDED.credits_reserved,
                    credits_consumed = EXCLUDED.credits_consumed,
                    estimate_basis = EXCLUDED.estimate_basis,
                    status = EXCLUDED.status,
                    expires_at = EXCLUDED.expires_at
                """,
                (
                    reservation.id,
                    reservation.tenant_id,
                    reservation.job_id,
                    reservation.segment_id,
                    reservation.credits_reserved,
                    reservation.credits_consumed,
                    Jsonb(reservation.estimate_basis),
                    reservation.status.value,
                    reservation.expires_at,
                    reservation.created_at,
                ),
            )
        return reservation

    def get(self, scope: TenantScope, reservation_id: str) -> Reservation | None:
        with self.db.scoped(scope) as cur:
            cur.execute(
                f"""
                SELECT {self._COLUMNS} FROM credit_reservation
                WHERE tenant_id = %s AND id = %s
                """,
                (scope.tenant_id, reservation_id),
            )
            row = cur.fetchone()
        return None if row is None else self._record(row)

    def open_for_tenant(self, scope: TenantScope) -> list[Reservation]:
        with self.db.scoped(scope) as cur:
            cur.execute(
                f"""
                SELECT {self._COLUMNS} FROM credit_reservation
                WHERE tenant_id = %s AND status = 'open' ORDER BY id
                """,
                (scope.tenant_id,),
            )
            rows = cur.fetchall()
        return [self._record(r) for r in rows]

    def for_job(self, scope: TenantScope, job_id: str) -> list[Reservation]:
        with self.db.scoped(scope) as cur:
            cur.execute(
                f"""
                SELECT {self._COLUMNS} FROM credit_reservation
                WHERE tenant_id = %s AND job_id = %s ORDER BY id
                """,
                (scope.tenant_id, job_id),
            )
            rows = cur.fetchall()
        return [self._record(r) for r in rows]

    def all_open(self) -> list[Reservation]:
        with self.db.scoped(None) as cur:
            cur.execute(
                f"SELECT {self._COLUMNS} FROM credit_reservation WHERE status = 'open' ORDER BY id"
            )
            rows = cur.fetchall()
        return [self._record(r) for r in rows]

    @staticmethod
    def _record(row: tuple[Any, ...]) -> Reservation:
        return Reservation(
            id=row[0],
            tenant_id=row[1],
            job_id=row[2],
            segment_id=row[3],
            credits_reserved=row[4],
            credits_consumed=row[5],
            estimate_basis=dict(row[6] or {}),
            status=ReservationStatus(row[7]),
            expires_at=row[8],
            created_at=row[9],
        )


class PostgresSubscriptionRepo(_Repo):
    """`subscription` (0001) plus the `topups` column 0005 added.

    `all()` is the renewal batch's read and is cross-tenant for the same reason as
    `ReservationRepo.all_open` — and carries the same caveat.
    """

    _COLUMNS = (
        "tenant_id, plan_id, status, renews_at, last_topup_at, cancelled_at, period_days, topups"
    )

    def get(self, scope: TenantScope) -> Subscription | None:
        with self.db.scoped(scope) as cur:
            cur.execute(
                f"SELECT {self._COLUMNS} FROM subscription WHERE tenant_id = %s",
                (scope.tenant_id,),
            )
            row = cur.fetchone()
        return None if row is None else self._record(row)

    def put(self, subscription: Subscription) -> Subscription:
        with self.db.scoped(TenantScope(tenant_id=subscription.tenant_id)) as cur:
            cur.execute(
                """
                INSERT INTO subscription
                    (tenant_id, plan_id, status, renews_at, last_topup_at, cancelled_at,
                     period_days, topups)
                VALUES (%s, %s, %s, %s, %s, %s, %s, %s)
                ON CONFLICT (tenant_id) DO UPDATE SET
                    plan_id = EXCLUDED.plan_id,
                    status = EXCLUDED.status,
                    renews_at = EXCLUDED.renews_at,
                    last_topup_at = EXCLUDED.last_topup_at,
                    cancelled_at = EXCLUDED.cancelled_at,
                    period_days = EXCLUDED.period_days,
                    topups = EXCLUDED.topups
                """,
                (
                    subscription.tenant_id,
                    subscription.plan_id,
                    subscription.status.value,
                    subscription.renews_at,
                    subscription.last_topup_at,
                    subscription.cancelled_at,
                    subscription.period_days,
                    list(subscription.topups),
                ),
            )
        return subscription

    def all(self) -> list[Subscription]:
        with self.db.scoped(None) as cur:
            cur.execute(f"SELECT {self._COLUMNS} FROM subscription ORDER BY tenant_id")
            rows = cur.fetchall()
        return [self._record(r) for r in rows]

    @staticmethod
    def _record(row: tuple[Any, ...]) -> Subscription:
        return Subscription(
            tenant_id=row[0],
            plan_id=row[1],
            status=SubscriptionStatus(row[2]),
            renews_at=row[3],
            last_topup_at=row[4],
            cancelled_at=row[5],
            period_days=row[6],
            topups=list(row[7] or []),
        )


__all__ = ["PostgresLedgerRepo", "PostgresReservationRepo", "PostgresSubscriptionRepo"]
