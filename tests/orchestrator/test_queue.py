"""The queue this section implements, and the starvation signal depth cannot provide.

`InMemoryTopicQueue` runs the same `QueueConformance` as `FakeQueue`, per `CLAUDE.md`: the real
implementation passes the *same* suite as the fake, because a fake that is easier than reality is
a lie every section built against it inherits.
"""

from __future__ import annotations

import pytest

from pfs_contracts.conformance import QueueConformance
from pfs_contracts.fakes import FakeQueue
from pfs_contracts.protocols import Queue
from pfs_orchestrator.clock import ManualClock
from pfs_orchestrator.queues import (
    STAGE_TOPIC,
    STARVATION_THRESHOLD_S,
    InMemoryTopicQueue,
    Topic,
    publish_ready,
)
from pfs_orchestrator.simulation import build_film_plan, build_simulation
from pfs_orchestrator.state import Stage

JOB = "job-1"


class TestInMemoryTopicQueueConformance(QueueConformance):
    def make_queue(self) -> Queue:
        return InMemoryTopicQueue(clock=ManualClock())


class TestFakeQueueConformance(QueueConformance):
    """The fake runs the identical suite, so a divergence shows up here rather than nine sections
    downstream."""

    def make_queue(self) -> Queue:
        return FakeQueue()


@pytest.fixture
def queue() -> InMemoryTopicQueue:
    return InMemoryTopicQueue(clock=ManualClock())


# --------------------------------------------------------------------------- #
# Protocol satisfaction
# --------------------------------------------------------------------------- #


def test_the_implementation_satisfies_the_structural_protocol(queue):
    """`oldest_ready_age_s` is NOT free-defaulted: omitting it fails `isinstance`, deliberately,
    because a queue answering "nothing is old" would disable the starvation alert while looking
    healthy."""
    assert isinstance(queue, Queue)


def test_a_queue_missing_the_age_method_is_not_a_queue():
    class Incomplete:
        def enqueue(self, topic, payload, *, delay_s=0.0):
            return "m1"

        def dequeue(self, topic):
            return None

        def ack(self, message_id):
            return None

        def depth(self, topic):
            return 0

    assert not isinstance(Incomplete(), Queue)


# --------------------------------------------------------------------------- #
# Age vs depth — the starvation signal
# --------------------------------------------------------------------------- #


def test_age_grows_while_depth_stays_flat(queue):
    """The failure the alert exists for: consumers all died. Depth flat, errors zero, latency zero
    because nothing is attempted."""
    queue.enqueue(Topic.GENERATION.value, {"n": 1})
    assert queue.depth(Topic.GENERATION.value) == 1

    assert queue.oldest_ready_age_s(Topic.GENERATION.value, now=10.0) == 10.0
    assert queue.oldest_ready_age_s(Topic.GENERATION.value, now=900.0) == 900.0
    assert queue.depth(Topic.GENERATION.value) == 1, "reading age must not consume"


def test_an_empty_topic_reports_zero(queue):
    assert queue.oldest_ready_age_s("nothing-here", now=1_000_000.0) == 0.0


def test_the_age_reported_is_the_OLDEST_not_the_newest(queue):
    queue.clock.advance(100.0)
    queue.enqueue("t", {"n": 1})
    queue.clock.advance(50.0)
    queue.enqueue("t", {"n": 2})
    assert queue.oldest_ready_age_s("t", now=200.0) == 100.0


def test_a_message_delayed_by_not_before_is_waiting_by_design_not_starving(queue):
    """Counting it would make every polling step in the film look like starvation, and an alert
    that fires on healthy behaviour gets muted."""
    queue.enqueue(Topic.GENERATION.value, {"n": 1}, delay_s=600.0)
    assert queue.depth(Topic.GENERATION.value) == 1
    assert queue.oldest_ready_age_s(Topic.GENERATION.value, now=10.0) == 0.0
    # Once its delay has passed it counts, measured from when it became ready — not from enqueue.
    assert queue.oldest_ready_age_s(Topic.GENERATION.value, now=700.0) == 100.0


def test_starving_lists_only_topics_past_the_threshold(queue):
    queue.enqueue(Topic.GENERATION.value, {"n": 1})
    queue.clock.advance(STARVATION_THRESHOLD_S + 1)
    queue.enqueue(Topic.MEDIA.value, {"n": 2})

    starving = queue.starving(now=queue.clock.now())
    assert set(starving) == {Topic.GENERATION.value}
    assert starving[Topic.GENERATION.value] > STARVATION_THRESHOLD_S


def test_a_drained_topic_stops_starving(queue):
    queue.enqueue(Topic.GENERATION.value, {"n": 1})
    queue.clock.advance(STARVATION_THRESHOLD_S + 1)
    assert queue.starving(now=queue.clock.now())

    queue.dequeue(Topic.GENERATION.value)
    assert queue.starving(now=queue.clock.now()) == {}


# --------------------------------------------------------------------------- #
# Delivery semantics
# --------------------------------------------------------------------------- #


def test_a_held_back_message_does_not_block_a_ready_one(queue):
    """A deferred poll must not stop a ready generation from being picked up."""
    queue.enqueue("t", {"n": "deferred"}, delay_s=100.0)
    queue.enqueue("t", {"n": "ready"})
    taken = queue.dequeue("t")
    assert taken is not None and taken[1]["n"] == "ready"


def test_delivery_is_fifo_among_ready_messages(queue):
    for n in range(3):
        queue.enqueue("t", {"n": n})
    assert [queue.dequeue("t")[1]["n"] for _ in range(3)] == [0, 1, 2]


def test_the_payload_is_copied_so_a_caller_cannot_mutate_a_queued_message(queue):
    payload = {"step_id": "s1"}
    queue.enqueue("t", payload)
    payload["step_id"] = "tampered"
    assert queue.dequeue("t")[1]["step_id"] == "s1"


def test_ack_is_advisory_because_dequeue_already_removed_the_message(queue):
    message_id = queue.enqueue("t", {})
    queue.dequeue("t")
    assert queue.ack(message_id) is None
    assert queue.depth("t") == 0


def test_the_queue_and_the_clock_cannot_drift(queue):
    """One clock by construction. A queue holding its own `now` deadlocks against a step whose
    `not_before` has passed the moment the two disagree."""
    queue.enqueue("t", {}, delay_s=10.0)
    assert queue.dequeue("t") is None
    queue.clock.advance(10.0)
    assert queue.dequeue("t") is not None


# --------------------------------------------------------------------------- #
# Routing, and what the scheduler does with the signal
# --------------------------------------------------------------------------- #


def test_every_stage_routes_to_exactly_one_worker_class():
    assert set(STAGE_TOPIC) == set(Stage)


def test_publish_ready_carries_enough_to_find_the_step(queue):
    publish_ready(queue, job_id=JOB, step_id="s1", stage=Stage.QC)
    taken = queue.dequeue(Topic.MEDIA.value)
    assert taken is not None
    assert taken[1] == {"job_id": JOB, "step_id": "s1", "stage": "qc"}


def test_the_tick_reports_starvation(tmp_path):
    """Surfaced on `TickReport` so an operator sees it without polling the queue separately."""
    sim = build_simulation(tmp_path, plan=build_film_plan(clips=2, segments=1))
    sim.start()
    assert sim.scheduler.tick().starving == {}

    # Nobody consumes for an hour: the hints the tick published go stale.
    sim.advance(3600.0)
    starving = sim.scheduler.tick().starving
    assert Topic.INGEST.value in starving
    assert starving[Topic.INGEST.value] >= 3600.0


def test_a_healthy_run_never_reports_starvation(tmp_path):
    """The alert must not fire on a film's own polling delays, or it gets muted.

    `polls_until_done=40` makes each clip take ~400s of simulated wall clock — past the threshold,
    and entirely healthy, because the provider moves `updated_at_external` on every poll. This is
    the case a naive age metric gets wrong.
    """
    sim = build_simulation(
        tmp_path, plan=build_film_plan(clips=4, segments=2), polls_until_done=40
    )
    sim.start()
    reports = []
    for _ in range(2000):
        reports.append(sim.scheduler.tick().starving)
        if not sim.runner.wave() and not sim.runner._advance_to_next_deadline():
            break

    assert sim.repo.get_job(JOB).status.value == "complete"
    assert sim.clock.now() > STARVATION_THRESHOLD_S, (
        "the run has to outlast the threshold for this to prove anything"
    )
    assert all(r == {} for r in reports), [r for r in reports if r]


def test_workers_consume_their_hints_so_the_age_metric_stays_honest(tmp_path):
    """Hints published and never consumed pile up until every topic looks starved. The lease is
    still the work claim — this only keeps the metric truthful."""
    sim = build_simulation(tmp_path, plan=build_film_plan(clips=4, segments=2))
    sim.start()
    sim.runner.run()

    assert sim.repo.get_job(JOB).status.value == "complete"
    assert {t.value: sim.queue.depth(t.value) for t in Topic} == {t.value: 0 for t in Topic}
