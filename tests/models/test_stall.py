"""Stall detection: the 47-minute task, and why the escalation order is not a preference.

Time is injected everywhere, so a 47-minute stall is reproduced in microseconds and the test
is deterministic.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from pfs_contracts.conformance import minimal_clip_spec
from pfs_contracts.domain.capabilities import MINIMAX_H3
from pfs_contracts.domain.enums import TaskStatus
from pfs_contracts.domain.values import TaskRef, TaskState
from pfs_contracts.fakes import Behaviour, FakeVideoModel
from pfs_models import MiniMaxH3Adapter, StallAction, StallDetector
from pfs_models.minimax import RecordedTransport, StallPolicy

REF = TaskRef(provider_id="minimax-h3", external_task_id="t-1", submitted_at="2026-01-01T00:00:00Z")

MINUTE = 60.0


def running(updated_at: str) -> TaskState:
    return TaskState(status=TaskStatus.RUNNING, updated_at_external=updated_at)


def queued(updated_at: str) -> TaskState:
    return TaskState(status=TaskStatus.QUEUED, updated_at_external=updated_at)


def detector(caps=MINIMAX_H3) -> StallDetector:
    return StallDetector(caps=caps)


# --------------------------------------------------------------------------- #


def test_advancing_updated_at_is_progress_not_a_stall() -> None:
    """Siblings finished in ~3 minutes; a long task is not automatically a stalled one."""
    d = detector()
    assert d.observe(REF, running("t0"), now=0.0).action is StallAction.WAIT
    verdict = d.observe(REF, running("t1"), now=40 * MINUTE)
    assert verdict.action is StallAction.WAIT
    assert verdict.stalled_for_s == 0.0


def test_a_frozen_updated_at_under_the_threshold_still_waits() -> None:
    """Never let a poll loop intervene on a task that may still be alive — clip 12's task was
    still `running` at a 33-minute ceiling and completed."""
    d = detector()
    d.observe(REF, running("frozen"), now=0.0)
    verdict = d.observe(REF, running("frozen"), now=10 * MINUTE)
    assert verdict.action is StallAction.WAIT
    assert not verdict.should_intervene


def test_a_stalled_queued_task_is_cancelled_then_resubmitted() -> None:
    """Cancellation works on `queued`, so there is no double exposure here."""
    d = detector()
    d.observe(REF, queued("frozen"), now=0.0)
    verdict = d.observe(REF, queued("frozen"), now=11 * MINUTE)

    assert verdict.action is StallAction.CANCEL_AND_RESUBMIT
    assert verdict.absorb_duplicate_cost is False
    assert "cancel first" in verdict.reason


def test_a_stalled_running_task_resubmits_and_absorbs_the_duplicate() -> None:
    """A running H3 task cannot be cancelled. Billing is full pass-through with exactly one
    exception, and this is it: the user must not pay twice for one clip."""
    d = detector()
    d.observe(REF, running("frozen"), now=0.0)
    verdict = d.observe(REF, running("frozen"), now=47 * MINUTE)

    assert verdict.action is StallAction.RESUBMIT_AND_ABSORB
    assert verdict.absorb_duplicate_cost is True
    assert "absorb the duplicate charge" in verdict.reason


def test_the_running_threshold_is_longer_than_the_queued_one() -> None:
    """Racing an uncancellable task spends real money, so the exposure is capped by waiting
    longer before racing."""
    policy = StallPolicy()
    assert policy.running_stall_s > policy.queued_stall_s

    d = detector()
    d.observe(REF, running("frozen"), now=0.0)
    assert d.observe(REF, running("frozen"), now=11 * MINUTE).action is StallAction.WAIT


def test_a_provider_that_cannot_cancel_at_all_always_absorbs() -> None:
    """No cancel endpoint means case 1 is unavailable and every stall costs us a duplicate —
    which is why `Capabilities` carries the task-control surface rather than the adapter
    assuming one."""
    caps = MINIMAX_H3.model_copy(update={"cancellable_states": frozenset()})
    d = detector(caps)
    d.observe(REF, queued("frozen"), now=0.0)
    verdict = d.observe(REF, queued("frozen"), now=30 * MINUTE)
    assert verdict.action is StallAction.RESUBMIT_AND_ABSORB


def test_forget_resets_a_task_after_resubmission() -> None:
    d = detector()
    d.observe(REF, running("frozen"), now=0.0)
    d.forget(REF)
    assert d.observe(REF, running("frozen"), now=47 * MINUTE).action is StallAction.WAIT


# --------------------------------------------------------------------------- #
# Wired into the adapter and exercised against the fake's STALL behaviour
# --------------------------------------------------------------------------- #


def test_the_adapter_reports_a_stall_verdict_from_its_own_polls(tmp_path: Path) -> None:
    clock = {"now": 0.0}
    transport = RecordedTransport(default_statuses=["running"])
    # A frozen updated_at across every poll is the reference failure exactly.
    transport.tasks.clear()
    adapter = MiniMaxH3Adapter(
        api_key="not-a-real-key", transport=transport, now=lambda: clock["now"]
    )
    ref = adapter.submit(minimal_clip_spec(tmp_path))
    adapter.transport.tasks[ref.external_task_id].updated_at = ["frozen"]  # type: ignore[attr-defined]

    adapter.poll(ref)
    assert adapter.stall_verdict(ref).action is StallAction.WAIT

    clock["now"] = 47 * MINUTE
    adapter.poll(ref)
    verdict = adapter.stall_verdict(ref)
    assert verdict.action is StallAction.RESUBMIT_AND_ABSORB
    assert verdict.absorb_duplicate_cost


def test_the_fakes_stall_behaviour_is_detected(tmp_path: Path) -> None:
    """`FakeVideoModel(behaviour=STALL)` returns RUNNING forever with a frozen updated_at.
    A detector that ignored the field would wait forever here."""
    model = FakeVideoModel(behaviour=Behaviour.STALL)
    ref = model.submit(minimal_clip_spec(tmp_path))
    d = StallDetector(caps=model.caps)

    d.observe(ref, model.poll(ref), now=0.0)
    for minute in range(1, 60):
        verdict = d.observe(ref, model.poll(ref), now=minute * MINUTE)
        if verdict.should_intervene:
            break
    else:  # pragma: no cover - a stall that is never detected is the bug this guards
        pytest.fail("a permanently stalled task was never detected")

    assert verdict.action is StallAction.RESUBMIT_AND_ABSORB
    assert minute * MINUTE >= StallPolicy().running_stall_s
