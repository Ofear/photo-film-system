"""Worker-class topics, and what the queue is actually for.

`docs/01 §3` splits workers into four classes because their resource profiles differ sharply:
ingest bursts on CPU, analysis waits on provider latency, generation is *almost pure waiting*
(3+ min per clip, so high concurrency and low CPU), and media is sustained CPU. Mixing them on
one topic means an encode queue starves QC, and it means the autoscaler has one signal for four
different shapes of load.

**The queue is a wake-up hint, not the work claim.** Every message is derivable from
`StepRepository.ready_steps`, and the scheduler re-derives on every tick. That is deliberate:
`pfs_contracts.protocols.Queue.ack` is advisory and `FakeQueue.dequeue` removes the message
outright, so a worker that dies between dequeue and completion loses it. If the queue were the
source of truth, that lost message would be a permanently stuck film. Because it is a hint, the
job completes with every message thrown away — the same property the Postgres-backed design of
`docs/01 §4` has, and one of this section's tests.
"""

from __future__ import annotations

from collections import defaultdict, deque
from dataclasses import dataclass, field
from enum import StrEnum
from typing import Any

from pfs_contracts.protocols import Queue

from .clock import Clock, ManualClock
from .state import Stage


class Topic(StrEnum):
    """One per worker class (`docs/01 §3`), plus the scheduler's own."""

    INGEST = "pfs.ingest"  # CPU bursts, short
    ANALYSIS = "pfs.analysis"  # network-bound, provider rate limits
    GENERATION = "pfs.generation"  # almost pure waiting; scale on in-flight count
    MEDIA = "pfs.media"  # CPU-heavy, sustained; own pool so encodes don't starve QC
    CONTROL = "pfs.control"  # gates, credits, scheduling


STAGE_TOPIC: dict[Stage, Topic] = {
    Stage.INGEST: Topic.INGEST,
    Stage.ANCHORS: Topic.INGEST,
    Stage.UNDERSTAND: Topic.ANALYSIS,
    Stage.CURATE: Topic.ANALYSIS,
    Stage.STORY: Topic.ANALYSIS,
    Stage.BEAT_GRID: Topic.ANALYSIS,
    Stage.TRANSITIONS: Topic.ANALYSIS,
    Stage.COMPILE: Topic.ANALYSIS,
    Stage.GENERATE: Topic.GENERATION,
    Stage.POLL: Topic.GENERATION,
    Stage.FETCH: Topic.GENERATION,
    Stage.QC: Topic.MEDIA,
    Stage.CHAIN_FRAME: Topic.MEDIA,
    Stage.ASSEMBLE: Topic.MEDIA,
    Stage.DELIVER: Topic.MEDIA,
    Stage.GATE_A: Topic.CONTROL,
    Stage.GATE_B: Topic.CONTROL,
    Stage.RESERVE: Topic.CONTROL,
    Stage.RELEASE: Topic.CONTROL,
}


def topic_for(stage: Stage) -> Topic:
    return STAGE_TOPIC[stage]


def publish_ready(
    queue: Queue, *, job_id: str, step_id: str, stage: Stage, delay_s: float = 0.0
) -> str:
    """Hint that a step is workable. `delay_s` mirrors the step's `not_before` so a deferred
    poll does not wake a worker ten seconds early on every tick."""
    return queue.enqueue(
        topic_for(stage).value,
        {"job_id": job_id, "step_id": step_id, "stage": stage.value},
        delay_s=delay_s,
    )


#: A topic whose oldest READY message is older than this has consumers that are not consuming
#: (`docs/07`, the queue-starvation alert). Generation is the slowest legitimate stage at ~3
#: minutes per clip, so five leaves room for one slow step without crying starvation.
STARVATION_THRESHOLD_S = 300.0


@dataclass
class InMemoryTopicQueue:
    """The orchestrator's own `Queue`. No Redis is available in this section, so this is what
    the scheduler actually runs against, and it passes the same `QueueConformance` as
    `FakeQueue` — a fake that is easier than reality is a lie nine sections inherit.

    One difference from `FakeQueue`, and it is a fix rather than a divergence: this reads its
    notion of *now* from the injected `Clock` instead of keeping its own. `FakeQueue` holds a
    private `now` that a test has to remember to advance in lockstep, and when the two drift a
    step whose `not_before` has passed sits behind a message the queue is still holding back —
    a deadlock visible only in the disagreement. With one clock there is nothing to keep in
    step.
    """

    clock: Clock = field(default_factory=ManualClock)
    _topics: dict[str, deque[tuple[str, dict[str, Any], float]]] = field(
        default_factory=lambda: defaultdict(deque)
    )
    _seq: int = 0

    # -- Queue protocol ---------------------------------------------------- #

    def enqueue(self, topic: str, payload: dict[str, Any], *, delay_s: float = 0.0) -> str:
        self._seq += 1
        message_id = f"q{self._seq}"
        self._topics[topic].append((message_id, dict(payload), self.clock.now() + delay_s))
        return message_id

    def dequeue(self, topic: str) -> tuple[str, dict[str, Any]] | None:
        """FIFO among messages that are ready. A message held back by `delay_s` is skipped, not
        blocking — a deferred poll must not stop a ready generation from being picked up."""
        now = self.clock.now()
        queued = self._topics[topic]
        for index, (message_id, payload, ready_at) in enumerate(queued):
            if ready_at <= now:
                del queued[index]
                return message_id, payload
        return None

    def ack(self, message_id: str) -> None:
        """Advisory, and deliberately a no-op.

        `dequeue` already removed the message, so there is nothing to confirm — which is exactly
        why this module's header says the queue is a hint and `StepRepository` is the truth. A
        worker that dies after dequeueing loses the message, and the next scheduler tick
        re-derives it from step state.
        """
        return None

    def depth(self, topic: str) -> int:
        return len(self._topics[topic])

    def oldest_ready_age_s(self, topic: str, *, now: float) -> float:
        """Age of the oldest READY message; 0.0 when nothing is ready.

        Depth cannot substitute for this, and that is the whole point: a topic whose consumers
        have all died holds a CONSTANT depth while nothing progresses — depth flat, error rate
        zero, latency zero because nothing is attempted. Age is the only signal that separates
        idle from starved.

        Only ready messages count. A message deliberately held back by `not_before` is waiting
        by design, and counting it would make every polling step in the film look like
        starvation — an alert that fires on healthy behaviour gets muted, and then it is not an
        alert.
        """
        ready = [ready_at for _, _, ready_at in self._topics[topic] if ready_at <= now]
        return max((now - ready_at for ready_at in ready), default=0.0)

    # -- operator view ----------------------------------------------------- #

    def starving(
        self, *, now: float, threshold_s: float = STARVATION_THRESHOLD_S
    ) -> dict[str, float]:
        """`topic -> age` for every topic past the threshold. Empty when healthy."""
        ages = {t.value: self.oldest_ready_age_s(t.value, now=now) for t in Topic}
        return {topic: age for topic, age in ages.items() if age > threshold_s}


__all__ = [
    "STAGE_TOPIC",
    "STARVATION_THRESHOLD_S",
    "InMemoryTopicQueue",
    "Topic",
    "publish_ready",
    "topic_for",
]
