"""Time, injected.

Reservations expire, subscriptions renew and signed URLs lapse — three behaviours that are
untestable against a real clock. Every module here reads time through `Clock`, so a test can
advance twenty-five hours without sleeping.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Protocol, runtime_checkable


@runtime_checkable
class Clock(Protocol):
    def now(self) -> datetime: ...


class SystemClock:
    """Production clock. UTC only — a naive datetime in a ledger is a future outage."""

    def now(self) -> datetime:
        return datetime.now(UTC)


@dataclass
class FixedClock:
    """Test clock. Never advances on its own, so ordering in the ledger is deterministic."""

    current: datetime = datetime(2026, 1, 1, tzinfo=UTC)

    def now(self) -> datetime:
        return self.current

    def advance(self, seconds: float) -> datetime:
        self.current += timedelta(seconds=seconds)
        return self.current


def iso(ts: datetime) -> str:
    """ISO-8601 with an explicit offset. `openapi.yaml` types these as date-time."""
    return ts.astimezone(UTC).isoformat().replace("+00:00", "Z")
