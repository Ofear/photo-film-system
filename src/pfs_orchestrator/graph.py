"""Building the job DAG — where the chain constraint stops being implicit.

`docs/03 §3`:

    Chain dependency is expressed in `depends_on`: clip N+1's generation step depends on
    clip N's chain-frame extraction step, which depends on clip N's acceptance. That single
    edge is what makes the serial constraint explicit and resumable rather than implicit in
    a loop.

The alternative — a `for clip in segment:` loop inside a worker — gets the same *order* and
loses everything else. You cannot resume half of it, you cannot see it, and the parallelism
across segments has to be bolted on around the outside. Expressed as edges, serial-within
and parallel-across fall out of one dependency rule, and the scheduler needs no concept of
either.

The chain edge lands on **both** COMPILE and GENERATE for a chained clip, and that is not
belt-and-braces. GENERATE needs the frame as its `first_frame`. COMPILE needs the frame because
the clip's opening sentence is *written from* what the previous clip actually ended on, and no
amount of planning can know that in advance. Wiring only GENERATE is what stopped the first real
film: seven prompts were all written at gate B, and the five that were not segment heads had no
`prev_clip_ending` to write from.

Two edge choices worth naming, because both look like omissions:

* **The segment tail gets no CHAIN_FRAME step.** Nothing follows it in the chain, and a
  segment boundary is a deliberate hard cut where no chain frame is *wanted* (`docs/01 §2`).
  Extracting one anyway would be harmless but dishonest: the graph would imply a dependency
  the film does not have.
* **A segment head's GENERATE depends on no chain frame at all.** Its `first_frame` is the
  anchor image. That is the only clip in a segment whose first frame exists before generation
  starts, and it is why segments can start simultaneously.

Step ids are deterministic (`job:stage:item_key`). Rebuilding the graph for a job that is
already half-run produces byte-identical ids, so recovery is a re-derivation rather than a
migration — and the repository's insert is an upsert that never touches an existing row.
"""

from __future__ import annotations

from collections import defaultdict

from .plan import FilmPlan
from .state import GATE_STAGES, Stage, StepStatus

#: `docs/01 §7`: "step retry with backoff; 3 attempts then escalate".
DEFAULT_MAX_ATTEMPTS = 3

#: A poll is not an attempt. It re-enqueues itself with a delay for as long as the provider
#: keeps reporting progress, and a stall — not a poll count — is what ends the wait
#: ("never let a poll loop give up while a task is still alive", `docs/01 §4`).
POLL_MAX_ATTEMPTS = 10_000


def step_id(job_id: str, stage: Stage, item_key: str) -> str:
    return f"{job_id}:{stage.value}:{item_key}"


def clip_key(clip_id: str, attempt: int) -> str:
    """The `item_key` for one generation ATTEMPT of a clip: `clip-7`, then `clip-7#2`.

    A QC-driven retry is a *new* set of steps rather than a reset of the old ones, because
    `succeeded` has no outgoing edge in the step state machine (`state.STEP_TRANSITIONS`) —
    the row that recorded a spend must never be resurrected, or the ledger stops being able
    to say what was paid for. Carrying the attempt in the item key is what makes that
    affordable: the attempt number, and therefore the `mutation_token`, is derivable from the
    step's identity alone, so a worker that restarts mid-repair reconstructs the same key
    rather than guessing at a counter.
    """
    if attempt < 1:
        raise ValueError(f"attempt is 1-based; got {attempt}")
    return clip_id if attempt == 1 else f"{clip_id}#{attempt}"


def parse_clip_key(item_key: str) -> tuple[str, int]:
    """Inverse of `clip_key`."""
    clip_id, _, suffix = item_key.partition("#")
    return clip_id, int(suffix) if suffix else 1


class GraphError(RuntimeError):
    pass


class JobGraph:
    """An immutable view over one job's steps, with the queries the scheduler needs."""

    def __init__(self, job_id: str, steps: list[JobStepSpec]) -> None:
        self.job_id = job_id
        self._steps = {s.id: s for s in steps}
        if len(self._steps) != len(steps):
            raise GraphError("duplicate step ids")
        self._dependents: dict[str, list[str]] = defaultdict(list)
        for step in steps:
            for dep in step.depends_on:
                if dep not in self._steps:
                    raise GraphError(f"step {step.id} depends on unknown step {dep}")
                self._dependents[dep].append(step.id)
        self._order = _topological_order(self._steps)

    @property
    def steps(self) -> tuple[JobStepSpec, ...]:
        return tuple(self._steps[i] for i in self._order)

    def __len__(self) -> int:
        return len(self._steps)

    def __contains__(self, step_ref: str) -> bool:
        return step_ref in self._steps

    def get(self, step_ref: str) -> JobStepSpec:
        return self._steps[step_ref]

    def dependents_of(self, step_ref: str) -> tuple[str, ...]:
        return tuple(self._dependents.get(step_ref, ()))

    def for_stage(self, stage: Stage) -> tuple[JobStepSpec, ...]:
        return tuple(s for s in self.steps if s.stage is stage)


def _topological_order(steps: dict[str, JobStepSpec]) -> list[str]:
    state: dict[str, int] = {}  # 0 = unvisited, 1 = on stack, 2 = done
    order: list[str] = []

    def visit(node: str, path: tuple[str, ...]) -> None:
        mark = state.get(node, 0)
        if mark == 2:
            return
        if mark == 1:
            cycle = " -> ".join([*path[path.index(node) :], node])
            raise GraphError(f"dependency cycle: {cycle}")
        state[node] = 1
        for dep in steps[node].depends_on:
            visit(dep, (*path, node))
        state[node] = 2
        order.append(node)

    for node in steps:
        visit(node, ())
    return order


class JobStepSpec:
    """The blueprint for a `JobStep` row: identity, edges and retry policy, no state.

    Separate from `JobStep` so graph building stays a pure function of the plan. A blueprint
    can be recomputed at any time and compared against what is stored; a row carrying live
    state cannot.
    """

    __slots__ = ("depends_on", "id", "item_key", "max_attempts", "stage", "starts_awaiting_input")

    def __init__(
        self,
        *,
        id: str,
        stage: Stage,
        item_key: str,
        depends_on: tuple[str, ...] = (),
        max_attempts: int = DEFAULT_MAX_ATTEMPTS,
    ) -> None:
        self.id = id
        self.stage = stage
        self.item_key = item_key
        self.depends_on = depends_on
        self.max_attempts = max_attempts
        self.starts_awaiting_input = stage in GATE_STAGES

    @property
    def initial_status(self) -> StepStatus:
        return StepStatus.PENDING

    def __repr__(self) -> str:  # pragma: no cover - debugging aid
        return f"JobStepSpec({self.stage.value}/{self.item_key}, deps={len(self.depends_on)})"


def build_job_graph(plan: FilmPlan) -> JobGraph:
    """The whole pipeline of `docs/01 §1` as a dependency graph for one film."""
    job = plan.job_id
    steps: list[JobStepSpec] = []

    def add(
        stage: Stage,
        item_key: str,
        deps: tuple[str, ...] = (),
        *,
        max_attempts: int = DEFAULT_MAX_ATTEMPTS,
    ) -> str:
        ident = step_id(job, stage, item_key)
        steps.append(
            JobStepSpec(
                id=ident,
                stage=stage,
                item_key=item_key,
                depends_on=deps,
                max_attempts=max_attempts,
            )
        )
        return ident

    uploaded = plan.asset_ids or tuple(
        dict.fromkeys(a for c in plan.clips for a in (c.from_asset_id, c.to_asset_id))
    )

    if not plan.discovers_its_route:
        # A film that did not have to be DISCOVERED skips ②-⑦ entirely, and that is not an
        # optimisation — those stages
        # exist to DISCOVER a film from photographs. Understand every photo, curate the set,
        # order it, quantize it to a beat grid, choose a device for every join. A written script
        # already decided all five, so each of those steps would have literally nothing to do,
        # and a step that runs with nothing to do is how a pipeline comes to look complete.
        #
        # What survives is what still has real work: the images are ingested and anchored, and
        # both gates run. **GATE A is not skipped.** `CLAUDE.md` rule 8 gets no exemption for
        # being scripted, and none for arriving pre-rendered either — a human still has to see
        # what the film will reference before anything is generated. The reference photo folder
        # held Memorial Day and memorial-ceremony photos alongside party shots, and a supplied
        # set is no more trustworthy than a discovered one.
        #
        # Two routes reach this branch and only ONE of them stops here. A scripted film really is
        # done after the gates: it carries no anchors, so it needs no CHAIN_FRAME. A PRE-PLANNED
        # film is an ordinary keyframe film from here on — it chains, and the chaining code below
        # is keyed on `plan.scripted`, not on this condition, so it keeps working unchanged.
        anchor_ids = [add(Stage.ANCHORS, asset, (add(Stage.INGEST, asset),)) for asset in uploaded]
        gate_a = add(Stage.GATE_A, "film", tuple(anchor_ids))
        gate_b = add(Stage.GATE_B, "film", (gate_a,))
    else:
        # Every uploaded photo is ingested and understood. Curation happens after, on all of
        # them, because a photo can only be excluded once its tone is known (docs/03 §1).
        understand_ids: list[str] = []
        for asset in uploaded:
            ingest = add(Stage.INGEST, asset)
            understand_ids.append(add(Stage.UNDERSTAND, asset, (ingest,)))

        curate = add(Stage.CURATE, "film", tuple(understand_ids))
        # GATE A is mandatory and never bypassed: the reference photo folder held Memorial Day
        # and memorial-ceremony photos alongside party shots (CLAUDE.md rule 8).
        gate_a = add(Stage.GATE_A, "film", (curate,))
        story = add(Stage.STORY, "film", (gate_a,))
        # Quantizing clip durations to the model's integer range needs the route, so ⑤ follows ④.
        beat_grid = add(Stage.BEAT_GRID, "film", (story,))

        # Only the CURATED photos are anchored — anchoring all 148 would burn CPU on photos
        # Gate A already excluded.
        selected = tuple(
            dict.fromkeys(a for c in plan.clips for a in (c.from_asset_id, c.to_asset_id))
        )
        anchor_ids = [add(Stage.ANCHORS, asset, (beat_grid,)) for asset in selected]

        transitions = add(Stage.TRANSITIONS, "film", (*anchor_ids, beat_grid))
        gate_b = add(Stage.GATE_B, "film", (transitions,))

    release_ids: list[str] = []
    for segment in plan.segments:
        # One reservation per segment, before its first clip is submitted (docs/06 §5.0).
        reserve = add(Stage.RESERVE, segment.segment_id, (gate_b,))
        previous_chain: str | None = None
        tail_qc: str | None = None

        previous_qc: str | None = None
        for clip in segment.clips:
            # Not read off the spec -- the plan does not carry one, and it does not need to.
            # `plan_scripted_film` groups a run of continuing scenes into ONE segment for
            # exactly this reason, so "scripted, and not the segment head" IS "continues the
            # previous scene". A scene that continues nothing was left as its own segment and
            # so is a head, with no predecessor to wait for.
            scripted_chain = plan.scripted and previous_qc is not None
            # THE CHAIN EDGE, and it lands on COMPILE, not only on GENERATE. A chained clip's
            # opening has to be written from the previous clip's REAL ending, and that frame
            # does not exist until CHAIN_FRAME has run. With COMPILE depending on gate_b
            # alone, every prompt in the film was written up front, and every chained clip
            # then escalated at stage ⑧ because `_require_resolved_opening` correctly refuses
            # to compile with no `prev_clip_ending` — five of seven clips on the first real
            # film. Absent on a segment head, which is what still lets segments fan out.
            #
            # A SCRIPTED clip chains on the predecessor's accepted VIDEO instead, so its edge
            # is on that clip's QC step and there is no CHAIN_FRAME to wait for. It must land
            # on GENERATE and must NOT land on COMPILE: the prompt for a reference-mode clip
            # names `<Video 1>` as a whole, not a frame out of it, so nothing in the prose
            # needs the predecessor's pixels. Adding it to COMPILE would serialise the LLM
            # calls for no reason and make a cheap stage wait on a paid one.
            chain_dep = (previous_chain,) if previous_chain else ()
            compile_id = add(Stage.COMPILE, clip.clip_id, (gate_b, *chain_dep))
            video_dep = (previous_qc,) if scripted_chain else ()
            gen_deps = (compile_id, reserve, *chain_dep, *video_dep)
            # `max_attempts` here is the TECHNICAL retry budget — provider 5xx, a transient
            # network drop — which the vendor does not charge for (`docs/01 §7`: 3 attempts
            # then escalate). The user's retry budget is a different counter entirely: it
            # governs QC-driven REgenerations, is enforced in `handlers.handle_qc`, and each
            # of its attempts is a new step with its own key.
            generate = add(Stage.GENERATE, clip.clip_id, gen_deps)
            poll = add(Stage.POLL, clip.clip_id, (generate,), max_attempts=POLL_MAX_ATTEMPTS)
            # Split from POLL so a download that hangs at 262144 bytes with the video already
            # complete server-side is re-FETCHED, never re-generated (docs/01 §7).
            fetch = add(Stage.FETCH, clip.clip_id, (poll,))
            qc = add(Stage.QC, clip.clip_id, (fetch,))
            tail_qc = qc
            previous_qc = qc
            # No CHAIN_FRAME for a scripted film: a reference-mode clip cannot accept a frame,
            # so extracting one would cost an ffmpeg pass per clip to produce a file nothing
            # reads.
            if clip is not segment.tail and not plan.scripted:
                previous_chain = add(Stage.CHAIN_FRAME, clip.clip_id, (qc,))

        assert tail_qc is not None  # a SegmentPlan cannot be empty
        release_ids.append(add(Stage.RELEASE, segment.segment_id, (tail_qc,)))

    assemble = add(Stage.ASSEMBLE, "film", tuple(release_ids))
    add(Stage.DELIVER, "film", (assemble,))

    return JobGraph(job, steps)


__all__ = [
    "DEFAULT_MAX_ATTEMPTS",
    "POLL_MAX_ATTEMPTS",
    "GraphError",
    "JobGraph",
    "JobStepSpec",
    "build_job_graph",
    "clip_key",
    "parse_clip_key",
    "step_id",
]
