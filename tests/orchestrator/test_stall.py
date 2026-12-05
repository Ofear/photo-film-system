"""Stall escalation, in the documented order (`docs/01 §4`, `docs/06 §5.2`)."""

from __future__ import annotations

import pytest

from pfs_contracts.domain.capabilities import MINIMAX_H3, Capabilities
from pfs_contracts.domain.enums import TaskStatus
from pfs_orchestrator.stall import (
    ESCALATION_ORDER,
    RUNNING_RACE_THRESHOLD_S,
    STALL_THRESHOLD_S,
    StallAction,
    StallPolicy,
)

NO_CANCEL = MINIMAX_H3.model_copy(update={"cancellable_states": frozenset()})
CANCELS_RUNNING = MINIMAX_H3.model_copy(
    update={"cancellable_states": frozenset({"queued", "running"})}
)


def assess(
    policy: StallPolicy,
    *,
    status: TaskStatus = TaskStatus.RUNNING,
    stalled_for_s: float = 0.0,
    progressed: bool = False,
    caps: Capabilities = MINIMAX_H3,
):
    return policy.assess(
        status=status, stalled_for_s=stalled_for_s, progressed=progressed, caps=caps
    )


# --------------------------------------------------------------------------- #
# The signal
# --------------------------------------------------------------------------- #


def test_forward_progress_is_a_changed_timestamp():
    verdict = assess(StallPolicy(), progressed=True, stalled_for_s=99_999.0)
    assert verdict.action is StallAction.HEALTHY


def test_below_the_threshold_we_simply_wait():
    verdict = assess(StallPolicy(), stalled_for_s=STALL_THRESHOLD_S - 1)
    assert verdict.action is StallAction.WAIT


def test_the_default_threshold_is_the_documented_ten_minutes():
    assert STALL_THRESHOLD_S == 600.0


# --------------------------------------------------------------------------- #
# Case 1: queued and cancellable -> cancel, then resubmit. No duplicate cost.
# --------------------------------------------------------------------------- #


def test_a_stalled_queued_task_is_cancelled_then_resubmitted():
    verdict = assess(
        StallPolicy(), status=TaskStatus.QUEUED, stalled_for_s=STALL_THRESHOLD_S + 1
    )
    assert verdict.action is StallAction.CANCEL_AND_RESUBMIT
    assert verdict.absorb_duplicate is False


# --------------------------------------------------------------------------- #
# Case 2: running cannot be cancelled -> wait longer, then race and absorb.
# --------------------------------------------------------------------------- #


def test_a_running_task_waits_a_longer_threshold_before_being_raced():
    """Racing an uncancellable task as eagerly as a cancellable one would pay twice for a task
    that was merely slow (`docs/06 §5.2`: cap the exposure)."""
    policy = StallPolicy()
    verdict = assess(policy, status=TaskStatus.RUNNING, stalled_for_s=STALL_THRESHOLD_S + 1)
    assert verdict.action is StallAction.WAIT_LONGER
    assert "not cancellable" in verdict.reason


def test_after_the_long_threshold_the_duplicate_is_absorbed_by_us():
    verdict = assess(
        StallPolicy(), status=TaskStatus.RUNNING, stalled_for_s=RUNNING_RACE_THRESHOLD_S
    )
    assert verdict.action is StallAction.RESUBMIT_ABSORB
    assert verdict.absorb_duplicate is True
    assert "billing the user twice" in verdict.reason


def test_the_long_threshold_still_intervenes_inside_the_47_minute_reference_stall():
    assert RUNNING_RACE_THRESHOLD_S < 47 * 60


# --------------------------------------------------------------------------- #
# The order comes from where cancellation works, so it reads `caps`
# --------------------------------------------------------------------------- #


def test_a_provider_with_no_cancel_endpoint_loses_case_one_entirely():
    """Which is why `Capabilities` carries the task-control surface (`docs/01 §4`)."""
    verdict = assess(
        StallPolicy(),
        status=TaskStatus.QUEUED,
        stalled_for_s=STALL_THRESHOLD_S + 1,
        caps=NO_CANCEL,
    )
    assert verdict.action is StallAction.WAIT_LONGER


def test_a_provider_that_can_cancel_a_running_task_never_needs_to_absorb():
    verdict = assess(
        StallPolicy(),
        status=TaskStatus.RUNNING,
        stalled_for_s=RUNNING_RACE_THRESHOLD_S * 10,
        caps=CANCELS_RUNNING,
    )
    assert verdict.action is StallAction.CANCEL_AND_RESUBMIT
    assert verdict.absorb_duplicate is False


def test_the_escalation_order_is_followed_as_the_stall_lengthens():
    """The documented order, walked end to end on one uncancellable task."""
    policy = StallPolicy()
    for elapsed in (0.0, STALL_THRESHOLD_S + 1, RUNNING_RACE_THRESHOLD_S):
        assess(policy, status=TaskStatus.RUNNING, stalled_for_s=elapsed)
    assert [v.action for v in policy.history] == [
        StallAction.WAIT,
        StallAction.WAIT_LONGER,
        StallAction.RESUBMIT_ABSORB,
    ]


def test_a_cancellable_task_short_circuits_to_the_cheap_remedy():
    policy = StallPolicy()
    for elapsed in (0.0, STALL_THRESHOLD_S + 1):
        assess(policy, status=TaskStatus.QUEUED, stalled_for_s=elapsed)
    assert [v.action for v in policy.history] == [
        StallAction.WAIT,
        StallAction.CANCEL_AND_RESUBMIT,
    ]


def test_declared_escalation_order_matches_the_actions_the_policy_can_return():
    assert set(ESCALATION_ORDER) == set(StallAction) - {StallAction.HEALTHY}
    assert ESCALATION_ORDER.index(StallAction.CANCEL_AND_RESUBMIT) < ESCALATION_ORDER.index(
        StallAction.RESUBMIT_ABSORB
    ), "cancelling is free; racing may double-bill. Cheap remedy first."


def test_a_race_threshold_shorter_than_the_cancel_threshold_is_rejected():
    with pytest.raises(ValueError, match="LONGER"):
        StallPolicy(threshold_s=600.0, running_race_threshold_s=60.0)
