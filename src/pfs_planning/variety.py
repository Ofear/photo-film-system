"""Variety enforcement on device *family* (V7).

The unit of variety is the family, not the device. The reference user was offered four
variations of "thing crosses the lens" as four distinct ideas and rejected them: *"you used
the same in wall transition already"*. Cloth → liquid → cloth are three devices and one
family.

This module deliberately mirrors `pfs_contracts.validation.rules._v7` rather than inventing
its own definition of "recent". Two reasons:

  1. A planner whose variety rule is *looser* than the validator emits violations; a planner
     whose rule is *stricter* silently narrows the film for no stated reason.
  2. V7's share test only engages from the 5th clip and computes the share the family *would*
     reach, `(count + 1) / (total + 1)`. Reimplementing that from the prose would get the
     off-by-one wrong, and the planner would propose a spec its own oracle rejects.

`FilmContext` is fed the clips planned **so far**, which is exactly what the validator will
see at Gate B for the clip currently being chosen.
"""

from __future__ import annotations

from collections.abc import Iterable, Sequence

from pfs_contracts.domain import DeviceFamily, FilmContext
from pfs_contracts.validation.rules import (
    MAX_FAMILY_SHARE,
    VARIETY_WINDOW,
)

from .devices import Device


class VarietyTracker:
    """Running family history for one film, and the V7 verdict for a candidate family."""

    def __init__(self) -> None:
        self._history: list[str] = []
        self._counts: dict[str, int] = {}

    # -- state ------------------------------------------------------------ #

    @property
    def clips_so_far(self) -> int:
        return len(self._history)

    @property
    def history(self) -> tuple[str, ...]:
        return tuple(self._history)

    def counts(self) -> dict[str, int]:
        return dict(self._counts)

    def film_context(self) -> FilmContext:
        """Exactly what `validate_static` will be given for the next clip."""
        return FilmContext(
            recent_families=tuple(self._history),
            family_counts=dict(self._counts),
            total_clips=len(self._history),
        )

    def record(self, family: DeviceFamily) -> None:
        key = family.value
        self._history.append(key)
        self._counts[key] = self._counts.get(key, 0) + 1

    # -- the rule --------------------------------------------------------- #

    def repeats_within_window(self, family: DeviceFamily) -> bool:
        return family.value in self._history[-VARIETY_WINDOW:]

    def would_exceed_share(self, family: DeviceFamily) -> bool:
        """The 35% whole-film cap. Inert below 5 planned clips, like the validator."""
        total = len(self._history)
        if total < 5:
            return False
        share = (self._counts.get(family.value, 0) + 1) / (total + 1)
        return share > MAX_FAMILY_SHARE

    def allows(self, family: DeviceFamily) -> bool:
        return not self.repeats_within_window(family) and not self.would_exceed_share(family)

    def projected_share(self, family: DeviceFamily) -> float:
        total = len(self._history)
        return (self._counts.get(family.value, 0) + 1) / (total + 1)

    # -- selection -------------------------------------------------------- #

    def choose(self, candidates: Sequence[Device]) -> Device | None:
        """First candidate whose family V7 allows, or None.

        `candidates` arrives risk-sorted from the device library, so this is "the safest
        device that does not repeat", never "a random different one". Returning None rather
        than the least-bad option is deliberate: the planner may not self-override an
        invariant (docs/02 §3), so an exhausted window has to surface as a decision — a
        hard cut — not as a quietly emitted violation.
        """
        for device in candidates:
            if not device.banned and self.allows(device.family):
                return device
        return None

    def blocked_reason(self, family: DeviceFamily) -> str:
        if self.repeats_within_window(family):
            return (
                f"{family.value!r} used within the last {VARIETY_WINDOW} clips "
                f"(recent: {self._history[-VARIETY_WINDOW:]})"
            )
        if self.would_exceed_share(family):
            return (
                f"{family.value!r} would reach {self.projected_share(family):.0%}, over the "
                f"{MAX_FAMILY_SHARE:.0%} cap"
            )
        return ""


def family_shares(families: Iterable[DeviceFamily | str]) -> dict[str, float]:
    """Final per-family share of a finished plan. Used for reporting and for the AC-M1-02
    assertion that no family exceeds 35%."""
    keys = [f.value if isinstance(f, DeviceFamily) else f for f in families]
    total = len(keys)
    if total == 0:
        return {}
    counts: dict[str, int] = {}
    for key in keys:
        counts[key] = counts.get(key, 0) + 1
    return {k: v / total for k, v in sorted(counts.items())}
