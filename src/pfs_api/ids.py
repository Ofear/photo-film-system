"""Identifier minting.

Sequential per prefix rather than random, because a ledger read in a dispute is read by a human:
`led_000004` after `led_000003` is a story, two UUIDs are not. Uniqueness only has to hold within
a deployment, and the counter is guarded so the parallel-request tests cannot mint a collision.
"""

from __future__ import annotations

import itertools
import threading
from collections.abc import Mapping


class IdFactory:
    def __init__(self) -> None:
        self._counters: dict[str, itertools.count[int]] = {}
        self._lock = threading.Lock()

    def next(self, prefix: str) -> str:
        with self._lock:
            counter = self._counters.setdefault(prefix, itertools.count(1))
            return f"{prefix}_{next(counter):06d}"

    def resume_after(self, highest: Mapping[str, int]) -> None:
        """Restart each prefix's counter above the highest id already stored.

        Called once at startup by the Postgres wiring (`container.postgres_container`). Without it
        the counters restart at 1 after a restart and `put` — an upsert, because it stands in for
        `dict[id] = record` — overwrites the row that already holds that id. A monotonic sequence
        is worth keeping for the reason it exists (a human reads the ledger), so the fix is to
        resume the counter, not to switch to random ids.
        """
        with self._lock:
            for prefix, value in highest.items():
                self._counters[prefix] = itertools.count(value + 1)
