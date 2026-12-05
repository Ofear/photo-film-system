"""Billing: the append-only ledger, reservations, subscriptions and credit arithmetic.

The rules this package implements are decided in `docs/06 §5` and must not be relitigated here:
every attempt is metered, billing is full pass-through, and the only absorbed cost is a duplicate
caused by our own stall-race on a `running` task.
"""

from .ledger import (
    RESERVATION_REF,
    SETTLED_KINDS,
    Balances,
    LedgerKind,
    LedgerRow,
    available_balance,
    reserved_total,
    settled_balance,
)
from .pricing import (
    DEFAULT_RETRY_FACTOR,
    ClipPricing,
    ceiling_credits,
    clip_credits,
    currency_estimate,
    effective_retry_factor,
    expected_credits,
    first_pass_credits,
    segment_ceiling,
)
from .repository import (
    InMemoryLedgerRepo,
    InMemoryReservationRepo,
    InMemorySubscriptionRepo,
    LedgerRepo,
    ReservationRepo,
    SubscriptionRepo,
)
from .reservations import DEFAULT_RESERVATION_TTL_S, Reservation, ReservationStatus
from .service import ABSORBED_STALL_NOTE, CreditService, SpendSummary
from .subscriptions import PLANS, Plan, Subscription, SubscriptionStatus

__all__ = [
    "ABSORBED_STALL_NOTE",
    "DEFAULT_RESERVATION_TTL_S",
    "DEFAULT_RETRY_FACTOR",
    "PLANS",
    "RESERVATION_REF",
    "SETTLED_KINDS",
    "Balances",
    "ClipPricing",
    "CreditService",
    "InMemoryLedgerRepo",
    "InMemoryReservationRepo",
    "InMemorySubscriptionRepo",
    "LedgerKind",
    "LedgerRepo",
    "LedgerRow",
    "Plan",
    "Reservation",
    "ReservationRepo",
    "ReservationStatus",
    "SpendSummary",
    "Subscription",
    "SubscriptionRepo",
    "SubscriptionStatus",
    "available_balance",
    "ceiling_credits",
    "clip_credits",
    "currency_estimate",
    "effective_retry_factor",
    "expected_credits",
    "first_pass_credits",
    "reserved_total",
    "segment_ceiling",
    "settled_balance",
]
