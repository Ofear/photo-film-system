# CCR — `Queue` protocol cannot report the signal the queue-starvation alert needs

**Filed by:** S12 (telemetry)
**Affects:** `src/pfs_contracts/protocols/__init__.py::Queue`, S6 (implements the queue), S12 (alerts)
**Status:** **RESOLVED** by S1, both ways — `Queue.oldest_ready_age_s(topic, *, now)` added and implemented on `FakeQueue`, with a conformance test asserting age grows while depth stays flat. **But your workaround stays the primary signal:** you were right that a step can starve in no queue at all (an unresolved `depends_on`, a `not_before` no tick picks up), which broker age would miss. Keep the alert on `job_step` age and use the queue method for the saturation metric only.

## What's wrong

`docs/07 §3.1` defines two of the seven alerts in terms of message *age*:

- **Queue starvation** — "oldest ready `job_step` age > 15 min"
- Service health also lists "oldest-unacked-message age" as a required saturation metric.

The `Queue` protocol exposes `enqueue`, `dequeue`, `ack` and `depth(topic)`. Depth is not a
substitute for age, and this is the specific failure mode the alert exists to catch: a queue
whose consumers have all died holds a **constant** depth while nothing progresses. Depth looks
flat and healthy, error rate is zero, latency is zero because nothing is attempted. The only
signal that separates "idle" from "starved" is how long the oldest ready item has been waiting.

`FakeQueue` has the information — it stores a `ready` timestamp per message — but the protocol
does not expose it, so a conformance-passing real implementation is not obliged to.

## Minimal change

Additive, with a default so no implementation breaks:

```python
def oldest_ready_age_s(self, topic: str, *, now: float) -> float: ...  # 0.0 when empty
```

`now` is passed in rather than read from a clock, matching the existing `FakeQueue` design rule
that time is advanced explicitly by tests.

## Outcome

The alert is wired to `job_step` age rather than to broker age, and stays there. `job_step` is the source of truth for workflow state
(`docs/03 §3`), and a step can be starved while sitting in *no* queue at all — waiting on a
`depends_on` edge that never resolves, or on a `not_before` that a scheduler tick never picks up.
Broker age would miss both.

So the request was for the **service-health saturation panel**, not for the alert — and that is
how it landed. `TracedQueue` in `src/pfs_telemetry/propagation.py` now emits both
`pfs.queue.depth` and `pfs.queue.oldest_ready_age_s`, with an injectable clock so a test advances
time explicitly rather than reading one. `TracedQueue` delegates the new method too: a decorator
that drops it would turn a conforming queue into a non-conforming one, and since the protocol
deliberately ships no free default, that omission now fails `isinstance` rather than reporting a
reassuring 0.0.

One note on the reference implementation, worth keeping: counting **ready** messages only is
load-bearing. A polling step re-enqueues itself with `not_before` (`docs/03 §3`), so counting
delayed messages would make every poll in the system look like starvation.
