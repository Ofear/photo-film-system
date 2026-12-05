"""Time, injected.

The orchestrator's whole job is scheduling, so it reads a clock constantly: `not_before`
for delayed re-enqueue, lease expiry, reservation expiry, stall thresholds. Every one of
those is a 10-to-30-minute duration in production, so a test that used a real clock would
either sleep for half an hour or fake the durations down until they no longer resemble the
thing being tested.

So time is a port. `ManualClock` is advanced explicitly and drives the queue's own `now`
in lockstep (`pfs_contracts.fakes.FakeQueue.advance`), because a step whose `not_before`
has passed while its queue message is still held back is a deadlock that only shows up
when the two clocks disagree.
"""

from __future__ import annotations

from typing import Protocol, runtime_checkable


@runtime_checkable
class Clock(Protocol):
    def now(self) -> float:
        """Monotonic seconds. Only differences are meaningful; the origin is arbitrary."""
        ...


class ManualClock:
    """A clock that only moves when a test says so."""

    def __init__(self, start: float = 0.0) -> None:
        self._now = start
        self._listeners: list[object] = []

    def now(self) -> float:
        return self._now

    def bind(self, queue_like: object) -> None:
        """Register anything exposing `advance(seconds)` so it moves with this clock.

        `FakeQueue` keeps its own `now`; binding it here is what stops the two from
        drifting apart.
        """
        self._listeners.append(queue_like)

    def advance(self, seconds: float) -> float:
        if seconds < 0:
            raise ValueError("time does not run backwards")
        self._now += seconds
        for listener in self._listeners:
            advance = getattr(listener, "advance", None)
            if callable(advance):
                advance(seconds)
        return self._now


__all__ = ["Clock", "ManualClock"]
