"""Stall detection.

One reference task sat `running` for **47 minutes** with no `updated_at` change while its
siblings finished in ~3, and a fresh submission beat it. `updated_at_external` is the only
signal that separates that from slow progress, which is why the contract makes the field
required rather than optional.

The escalation order is dictated by a vendor constraint, not by preference: **MiniMax cancels
`queued` tasks only** — a `running` task cannot be cancelled (`docs/06 §5.2`). So:

1. Stalled while **queued** → cancel, then resubmit. No double exposure.
2. Stalled while **running** → cannot cancel. Wait to a longer threshold, then resubmit and
   **absorb the duplicate charge ourselves**. Billing is otherwise full pass-through, and
   this is the single exception: the user would be paying twice for one clip through no
   choice of their own.

Consequence for a provider with no cancel endpoint at all: case 1 is unavailable and every
stall costs us a duplicate. That is why `Capabilities` carries `cancellable_states` rather
than the adapter assuming.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import StrEnum

from pfs_contracts.domain.capabilities import Capabilities
from pfs_contracts.domain.values import TaskRef, TaskState

#: `docs/01 §4`: unchanged for ~10 minutes means intervene.
QUEUED_STALL_S = 600.0

#: Longer, because a running task cannot be cancelled, so racing it spends real money. The
#: reference stall ran 47 minutes; 25 minutes caps the exposure while still beating it.
RUNNING_STALL_S = 1500.0


class StallAction(StrEnum):
    WAIT = "wait"
    CANCEL_AND_RESUBMIT = "cancel_and_resubmit"
    RESUBMIT_AND_ABSORB = "resubmit_and_absorb"


@dataclass(frozen=True)
class StallPolicy:
    queued_stall_s: float = QUEUED_STALL_S
    running_stall_s: float = RUNNING_STALL_S


@dataclass(frozen=True)
class StallVerdict:
    """What the poller should do next, and why — the `reason` is written for an operator."""

    action: StallAction
    stalled_for_s: float
    reason: str
    #: True only for RESUBMIT_AND_ABSORB. The generation row must be written at zero credits
    #: so the true cost stays visible in BI (`docs/01 §4` step 3).
    absorb_duplicate_cost: bool = False

    @property
    def should_intervene(self) -> bool:
        return self.action is not StallAction.WAIT


@dataclass
class _Observation:
    updated_at: str
    first_seen_at: float


@dataclass
class StallDetector:
    """Tracks `updated_at_external` per task.

    Time is injected (`now`) rather than read from a clock, so a 47-minute stall is testable
    in microseconds and a test that passes once passes always.
    """

    caps: Capabilities
    policy: StallPolicy = field(default_factory=StallPolicy)
    _seen: dict[str, _Observation] = field(default_factory=dict)

    def observe(self, ref: TaskRef, state: TaskState, now: float) -> StallVerdict:
        key = ref.external_task_id
        previous = self._seen.get(key)

        if previous is None or previous.updated_at != state.updated_at_external:
            # Server-side progress. Reset the clock — this is what distinguishes a stall from
            # a task that is simply slow.
            self._seen[key] = _Observation(state.updated_at_external, now)
            return StallVerdict(
                action=StallAction.WAIT,
                stalled_for_s=0.0,
                reason="updated_at advanced; the task is making progress",
            )

        stalled_for = now - previous.first_seen_at
        cancellable = state.status.value in self.caps.cancellable_states

        if cancellable:
            if stalled_for < self.policy.queued_stall_s:
                return self._wait(stalled_for, self.policy.queued_stall_s)
            return StallVerdict(
                action=StallAction.CANCEL_AND_RESUBMIT,
                stalled_for_s=stalled_for,
                reason=(
                    f"no server-side progress for {stalled_for:.0f}s while "
                    f"{state.status.value!r}, which this provider can cancel — cancel first, "
                    "then resubmit, so nothing is paid twice"
                ),
            )

        if stalled_for < self.policy.running_stall_s:
            return self._wait(stalled_for, self.policy.running_stall_s)
        return StallVerdict(
            action=StallAction.RESUBMIT_AND_ABSORB,
            stalled_for_s=stalled_for,
            absorb_duplicate_cost=True,
            reason=(
                f"no server-side progress for {stalled_for:.0f}s while {state.status.value!r}; "
                f"this provider cancels only {sorted(self.caps.cancellable_states)}, so the "
                "task cannot be stopped. Resubmit and absorb the duplicate charge — the user "
                "must not pay twice for one clip"
            ),
        )

    def forget(self, ref: TaskRef) -> None:
        """Drop a task's history, e.g. after a resubmission replaces it."""
        self._seen.pop(ref.external_task_id, None)

    @staticmethod
    def _wait(stalled_for: float, threshold: float) -> StallVerdict:
        return StallVerdict(
            action=StallAction.WAIT,
            stalled_for_s=stalled_for,
            reason=(
                f"updated_at unchanged for {stalled_for:.0f}s, under the {threshold:.0f}s "
                "threshold; never intervene on a task that may still be alive"
            ),
        )


__all__ = [
    "QUEUED_STALL_S",
    "RUNNING_STALL_S",
    "StallAction",
    "StallDetector",
    "StallPolicy",
    "StallVerdict",
]
