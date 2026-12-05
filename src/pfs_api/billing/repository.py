"""Persistence ports for billing, plus an in-memory implementation.

No Postgres exists in this build, so persistence sits behind these three protocols and the SQL
in `migrations/` is written but never run. The in-memory store is not a toy: the property tests
and the parallel-request oversell test run against it, and the transaction boundary it stands in
for is named explicitly on every method that needs one.

**Where the transaction is.** `CreditService` holds one lock and does check-and-reserve inside
it. In Postgres the equivalent is a `SELECT … FOR UPDATE` on the tenant's billing row (or a
`SERIALIZABLE` transaction) around the same read-then-insert. The lock is not an implementation
detail — it *is* the anti-oversell mechanism, so it lives in the service where the invariant is,
not scattered across the store.
"""

from __future__ import annotations

from typing import Protocol, runtime_checkable

from ..identity import TenantScope
from .ledger import LedgerRow
from .reservations import Reservation
from .subscriptions import Subscription


@runtime_checkable
class LedgerRepo(Protocol):
    """Append-only. There is deliberately no `update` and no `delete`."""

    def append(self, row: LedgerRow) -> LedgerRow: ...
    def rows(self, scope: TenantScope) -> list[LedgerRow]: ...
    def recent(self, scope: TenantScope, limit: int) -> list[LedgerRow]: ...


@runtime_checkable
class ReservationRepo(Protocol):
    def put(self, reservation: Reservation) -> Reservation: ...
    def get(self, scope: TenantScope, reservation_id: str) -> Reservation | None: ...
    def open_for_tenant(self, scope: TenantScope) -> list[Reservation]: ...
    def for_job(self, scope: TenantScope, job_id: str) -> list[Reservation]: ...
    def all_open(self) -> list[Reservation]: ...


@runtime_checkable
class SubscriptionRepo(Protocol):
    def get(self, scope: TenantScope) -> Subscription | None: ...
    def put(self, subscription: Subscription) -> Subscription: ...
    def all(self) -> list[Subscription]: ...


class InMemoryLedgerRepo:
    def __init__(self) -> None:
        self._rows: list[LedgerRow] = []

    def append(self, row: LedgerRow) -> LedgerRow:
        self._rows.append(row)
        return row

    def rows(self, scope: TenantScope) -> list[LedgerRow]:
        return [r for r in self._rows if r.tenant_id == scope.tenant_id]

    def recent(self, scope: TenantScope, limit: int) -> list[LedgerRow]:
        return list(reversed(self.rows(scope)))[:limit]


class InMemoryReservationRepo:
    def __init__(self) -> None:
        self._items: dict[str, Reservation] = {}

    def put(self, reservation: Reservation) -> Reservation:
        self._items[reservation.id] = reservation
        return reservation

    def get(self, scope: TenantScope, reservation_id: str) -> Reservation | None:
        found = self._items.get(reservation_id)
        if found is None or found.tenant_id != scope.tenant_id:
            return None
        return found

    def open_for_tenant(self, scope: TenantScope) -> list[Reservation]:
        return [
            r for r in self._items.values() if r.tenant_id == scope.tenant_id and r.is_open
        ]

    def for_job(self, scope: TenantScope, job_id: str) -> list[Reservation]:
        return [
            r
            for r in self._items.values()
            if r.tenant_id == scope.tenant_id and r.job_id == job_id
        ]

    def all_open(self) -> list[Reservation]:
        return [r for r in self._items.values() if r.is_open]


class InMemorySubscriptionRepo:
    def __init__(self) -> None:
        self._items: dict[str, Subscription] = {}

    def get(self, scope: TenantScope) -> Subscription | None:
        return self._items.get(scope.tenant_id)

    def put(self, subscription: Subscription) -> Subscription:
        self._items[subscription.tenant_id] = subscription
        return subscription

    def all(self) -> list[Subscription]:
        return list(self._items.values())
