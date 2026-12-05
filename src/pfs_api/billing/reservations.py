"""Credit reservations.

A reservation is the mechanism that makes overselling impossible: authorisation reads
`available = settled - open reservations`, so two concurrent jobs cannot both pass the check
(`docs/03 §1`).

It is also what stops a job dying mid-chain. With chaining, running out of credits partway
strands the *rest of the film* — the reference run hit HTTP 402 three times mid-run — so a
segment's ceiling is reserved before its first clip is submitted, and a job that cannot reserve
**pauses** rather than failing dirty (`docs/06 §5.0`).

Reservations **expire**. A crashed worker must not permanently sequester a tenant's credits
(`docs/03 §1` rule 3), and nothing else in the system will notice that it should.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from enum import StrEnum
from typing import Any

#: A segment's reservation outlives a human gate but not a crashed worker. 24h is well past the
#: longest observed segment (~20 minutes for 6 clips) and well short of a leaked week.
DEFAULT_RESERVATION_TTL_S = 24 * 3600


class ReservationStatus(StrEnum):
    OPEN = "open"
    CONSUMED = "consumed"
    RELEASED = "released"
    EXPIRED = "expired"


@dataclass
class Reservation:
    """Mutable by design — this is a record, not a contract value object.

    `credits_consumed` accumulates so `remaining` is derivable; the authoritative history is
    still the ledger, and `reserved_total()` folds the same number from the rows.
    """

    id: str
    tenant_id: str
    job_id: str
    segment_id: str
    credits_reserved: int
    estimate_basis: dict[str, Any] = field(default_factory=dict)
    status: ReservationStatus = ReservationStatus.OPEN
    credits_consumed: int = 0
    expires_at: datetime | None = None
    created_at: datetime | None = None

    @property
    def remaining(self) -> int:
        """Never negative: a pass-through overspend lands on the settled balance, not here."""
        return max(0, self.credits_reserved - self.credits_consumed)

    @property
    def is_open(self) -> bool:
        return self.status is ReservationStatus.OPEN

    def is_expired_at(self, now: datetime) -> bool:
        return self.is_open and self.expires_at is not None and self.expires_at <= now
