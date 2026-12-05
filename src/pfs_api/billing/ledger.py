"""The append-only credit ledger and its two folds.

`docs/03 §1`: *never store a mutable balance.* Both balances are folds, and there are two of
them for a reason that is not stylistic —

    settled_balance   = Σ delta_credits WHERE kind IN (grant, subscription_topup,
                                                       consume, refund, expiry, adjustment)
    available_balance = settled_balance - Σ open reservations

Authorisation uses **available**. Using `settled` lets two concurrent jobs both pass the check
and oversell (`openapi.yaml` /credits, `docs/03 §1`).

`reserve` and `release` rows are recorded but deliberately excluded from the settled fold: a
reservation is not a charge. Their effect on the available balance comes from the reservation
records, so a reserve row and its reservation can never disagree.

`balance_after` is the **available** balance immediately after the row. That choice is stated
once, here: it is the only one of the two that moves on every kind of row, so it is the one worth
denormalising for audit. Both folds stay recomputable from the rows plus reservations.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from enum import StrEnum
from typing import Any


class LedgerKind(StrEnum):
    """Frozen by `openapi.yaml` components.schemas.LedgerEntry.kind."""

    GRANT = "grant"
    SUBSCRIPTION_TOPUP = "subscription_topup"
    RESERVE = "reserve"
    RELEASE = "release"
    CONSUME = "consume"
    REFUND = "refund"
    EXPIRY = "expiry"
    ADJUSTMENT = "adjustment"


#: The settled fold's membership. `docs/03 §1`, verbatim.
SETTLED_KINDS: frozenset[LedgerKind] = frozenset(
    {
        LedgerKind.GRANT,
        LedgerKind.SUBSCRIPTION_TOPUP,
        LedgerKind.CONSUME,
        LedgerKind.REFUND,
        LedgerKind.EXPIRY,
        LedgerKind.ADJUSTMENT,
    }
)

#: Kinds that move reservations rather than the settled balance.
RESERVATION_KINDS: frozenset[LedgerKind] = frozenset({LedgerKind.RESERVE, LedgerKind.RELEASE})


@dataclass(frozen=True)
class LedgerRow:
    """One immutable ledger row. Corrections are new `adjustment` rows, never updates.

    `job_id` is internal attribution only — it is not part of the wire schema, which exposes
    `ref_type`/`ref_id`. Per-job live spend has to come from somewhere, and re-deriving it by
    joining generations back to jobs would put pipeline knowledge in the API.
    """

    id: str
    tenant_id: str
    ts: datetime
    delta_credits: int
    kind: LedgerKind
    ref_type: str
    ref_id: str
    balance_after: int
    note: str = ""
    job_id: str | None = None
    meta: dict[str, Any] = field(default_factory=dict)


def settled_balance(rows: list[LedgerRow]) -> int:
    """Fold the settled balance from events. The only definition of `settled` in the codebase."""
    return sum(r.delta_credits for r in rows if r.kind in SETTLED_KINDS)


def available_balance(rows: list[LedgerRow], open_reservations: int) -> int:
    """Fold the available balance. Never a stored number."""
    return settled_balance(rows) - open_reservations


#: Ledger rows about a reservation point at it with this `ref_type`.
RESERVATION_REF = "reservation"


def reserved_total(rows: list[LedgerRow]) -> int:
    """Open reservations folded from the *rows alone*, per reservation.

        remaining(r) = max(0, reserved - released - consumed_against_r)

    The clamp is not cosmetic: billing is full pass-through, so a `consume` records a charge the
    vendor already made and may exceed what was reserved (`docs/06 §5.2`). A reservation cannot go
    negative; the overspend simply lands on the settled balance.

    This exists to cross-check the reservation records against the ledger. If the two ever
    disagree, one of them is lying and a dispute becomes unresolvable — so a property test
    asserts they never do.
    """
    reserved: dict[str, int] = {}
    spent: dict[str, int] = {}
    for row in rows:
        if row.kind is LedgerKind.RESERVE and row.ref_type == RESERVATION_REF:
            reserved[row.ref_id] = reserved.get(row.ref_id, 0) + -row.delta_credits
        elif row.kind is LedgerKind.RELEASE and row.ref_type == RESERVATION_REF:
            spent[row.ref_id] = spent.get(row.ref_id, 0) + row.delta_credits
        elif row.kind is LedgerKind.CONSUME:
            against = row.meta.get("reservation_id")
            if isinstance(against, str):
                spent[against] = spent.get(against, 0) + -row.delta_credits
    return sum(max(0, total - spent.get(rid, 0)) for rid, total in reserved.items())


@dataclass(frozen=True)
class Balances:
    """What `GET /credits` returns, and what the entitlement gate reads."""

    settled: int
    available: int
    open_reservations: int
