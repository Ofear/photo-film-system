"""Stall detection and escalation — mandatory, and order-dependent.

The reference project had a task sit `running` for 47 minutes with no progress while its
siblings finished in about 3. A fresh submission beat it. So a poll loop that only watches
`status` waits forever, and one that gives up on a timer kills tasks that were still alive.
The only usable signal is `updated_at_external` staying unchanged (`docs/01 §4`), which is why
`TaskState` makes that field required.

**The escalation order is not a preference — it follows from where cancellation works.**
MiniMax cancels a `queued` task only; a `running` task cannot be cancelled (`docs/06 §5.2`).
So:

1. Still `queued` → **cancel, then resubmit**. Clean, no duplicate cost.
2. `running` → cannot cancel. Wait to a *longer* threshold, then resubmit and **absorb the
   duplicate charge ourselves** rather than billing the user twice for one clip.
3. Either way, record the duplicate as a **zero-credit** generation row so the true cost stays
   visible in BI.

Doing 2 first would double-bill a clip that a cancel could have cleaned up for free. Skipping
the longer threshold in 2 would race a task that was merely slow, paying twice for nothing.
And a provider with no cancel endpoint at all makes step 1 unavailable — so this module reads
`caps.cancellable_states` rather than assuming MiniMax's, which is why `Capabilities` carries
the task-control surface and not just generation parameters.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import StrEnum

from pfs_contracts.domain.capabilities import Capabilities
from pfs_contracts.domain.enums import TaskStatus

#: No change in `updated_at_external` for this long ⇒ intervene (`docs/01 §4`: "~10 minutes").
STALL_THRESHOLD_S = 600.0

#: A `running` task cannot be cancelled, so racing it risks paying twice. Wait to this much
#: longer threshold first — the reference stall ran 47 minutes, so 30 still intervenes well
#: inside the window where a resubmission won (`docs/06 §5.2`: "cap the exposure by only
#: racing after a long stall threshold").
RUNNING_RACE_THRESHOLD_S = 1800.0


class StallAction(StrEnum):
    HEALTHY = "healthy"  # the provider moved its timestamp; reset the stall clock
    WAIT = "wait"  # unchanged, but not yet past the threshold
    CANCEL_AND_RESUBMIT = "cancel_and_resubmit"  # case 1: queued and cancellable
    WAIT_LONGER = "wait_longer"  # case 2, first half: running, holding off the race
    RESUBMIT_ABSORB = "resubmit_absorb"  # case 2, second half: race it, we pay for the dupe


#: The documented order, as data. Tests assert against this rather than re-typing it, so a
#: reordering has to change the documentation of the order to pass.
ESCALATION_ORDER: tuple[StallAction, ...] = (
    StallAction.WAIT,
    StallAction.CANCEL_AND_RESUBMIT,
    StallAction.WAIT_LONGER,
    StallAction.RESUBMIT_ABSORB,
)


@dataclass(frozen=True)
class StallVerdict:
    action: StallAction
    stalled_for_s: float
    reason: str
    #: True when the resubmission's duplicate cost must NOT reach the user.
    absorb_duplicate: bool = False


@dataclass
class StallPolicy:
    threshold_s: float = STALL_THRESHOLD_S
    running_race_threshold_s: float = RUNNING_RACE_THRESHOLD_S
    #: Every verdict this policy has returned, newest last. The escalation *order* is a
    #: documented behaviour, so it has to be observable to be testable.
    history: list[StallVerdict] = field(default_factory=list)

    def __post_init__(self) -> None:
        if self.running_race_threshold_s < self.threshold_s:
            raise ValueError(
                "the running-task race threshold must be LONGER than the cancel threshold; "
                "racing an uncancellable task as eagerly as a cancellable one bills the user "
                "twice for one clip (docs/06 §5.2)"
            )

    def assess(
        self,
        *,
        status: TaskStatus,
        stalled_for_s: float,
        progressed: bool,
        caps: Capabilities,
    ) -> StallVerdict:
        verdict = self._assess(
            status=status, stalled_for_s=stalled_for_s, progressed=progressed, caps=caps
        )
        self.history.append(verdict)
        return verdict

    def _assess(
        self,
        *,
        status: TaskStatus,
        stalled_for_s: float,
        progressed: bool,
        caps: Capabilities,
    ) -> StallVerdict:
        if progressed:
            return StallVerdict(
                StallAction.HEALTHY, stalled_for_s, "provider moved updated_at_external"
            )
        if stalled_for_s < self.threshold_s:
            return StallVerdict(
                StallAction.WAIT,
                stalled_for_s,
                f"unchanged for {stalled_for_s:.0f}s, under the {self.threshold_s:.0f}s threshold",
            )

        cancellable = status.value in caps.cancellable_states
        if cancellable:
            return StallVerdict(
                StallAction.CANCEL_AND_RESUBMIT,
                stalled_for_s,
                f"task is {status.value!r} and cancellable: cancel then resubmit, no "
                "duplicate cost",
            )

        if stalled_for_s < self.running_race_threshold_s:
            return StallVerdict(
                StallAction.WAIT_LONGER,
                stalled_for_s,
                f"task is {status.value!r} and not cancellable "
                f"({sorted(caps.cancellable_states)}); holding off the race until "
                f"{self.running_race_threshold_s:.0f}s to cap duplicate exposure",
            )

        return StallVerdict(
            StallAction.RESUBMIT_ABSORB,
            stalled_for_s,
            f"task is {status.value!r} and stalled {stalled_for_s:.0f}s with no way to "
            "cancel; resubmitting and absorbing the duplicate ourselves rather than billing "
            "the user twice for one clip",
            absorb_duplicate=True,
        )


__all__ = [
    "ESCALATION_ORDER",
    "RUNNING_RACE_THRESHOLD_S",
    "STALL_THRESHOLD_S",
    "StallAction",
    "StallPolicy",
    "StallVerdict",
]
