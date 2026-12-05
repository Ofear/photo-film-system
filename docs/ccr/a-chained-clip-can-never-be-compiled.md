# CCR — a chained clip can never be compiled, so the prompt ledger holds only segment heads

**Filed by:** S13 · Pipeline (the composition root)
**Against:** `src/pfs_orchestrator/graph.py`, `src/pfs_orchestrator/handlers.py`,
`src/pfs_models/` (whoever owns the words), `src/pfs_contracts/domain/spec.py::ClipContext`
**Status:** OPEN. Found by running a whole film through `build_runtime`; three findings, one root.
**Kind:** correctness, and one of them is a money risk on the first real generation.

## The symptom

The first film driven through a real `Runtime` stopped dead:

```
blocked: compile/clip-02=escalated, compile/clip-03=escalated, compile/clip-04=escalated,
         compile/clip-05=escalated, compile/clip-06=escalated
```

Five of seven clips. Every clip that is not a segment head, escalated at stage ⑧ — and correctly:
`H3KeyframeCompiler._require_resolved_opening` refuses to compile a chained clip with no
`ClipContext.prev_clip_ending`, which is the rule that stops 19b's fabricated plaque.

## Three findings

### 1. The graph compiles before the frame it must compile from exists

`build_job_graph` gives every COMPILE step one dependency: `gate_b`. So all seven prompts are
written up front. But a chained clip's opening must be described from the previous clip's *real*
ending, which does not exist until that clip has been generated, fetched, judged and had its last
frame extracted — the CHAIN_FRAME step.

The edge is missing, and it is the same edge the chain already has for GENERATE. Ask: make
`COMPILE(clip N+1)` depend on `CHAIN_FRAME(clip N)` for every clip but a segment head. Nothing
else about the graph changes, and the segment heads still compile in the first wave, so segments
still fan out in parallel.

### 2. Nothing in the system produces `prev_clip_ending`

Fixing the edge alone changes nothing, because there is still no producer for the field. What
exists at that moment is `FrameInspector.inspect(frame) -> ResolvedFrameFacts`, which is
`objects_visible` and a `source` — facts, not a sentence. `ClipContext.prev_clip_ending` is
`str | None`, and it is emitted verbatim into the prompt:

```python
# h3_keyframe.py
if ctx.prev_clip_ending:
    ... f"{ctx.prev_clip_ending.rstrip('.')}."
```

So whoever writes it is writing prompt prose, which is S5's alone (`docs/08 §7 item 2`). The
composition root will not author it, and a `ResolvedFrameFacts` cannot be handed to the compiler
because the compile signature is fixed at `(spec, ctx)` (`docs/02 §4`).

Ask, in preference order:

1. **S5 renders it.** A function in `pfs_models.prose` that turns `ResolvedFrameFacts` (plus the
   people the frame contained, which `ClipContext.resolved_first_frame_people` already carries)
   into the one clause the compiler needs. The facts come from the inspector; the words stay S5's.
2. Or a `BytesVisionProvider`-style port that returns a *described* frame, owned by S3, with the
   sentence constrained the way analysis output already is (speech-trimmed, V12-capped).

Anything that has the orchestrator or this package composing the clause should be refused.

### 3. Nothing calls `MiniMaxH3Adapter.stage()`, so a real run compiles from a default context

This is the money risk, and it is invisible today because no film has been generated.

`MiniMaxH3Adapter`'s own docstring: *"`submit()` compiles if nothing was staged … the generation
worker pre-compiles with the real context and calls `stage()`; compiling from a default context
inside `submit` is the fallback for the first clip of a film."* No caller anywhere stages
anything: `handle_generate` builds a `ClipSpec` and calls `rt.model.submit(clip_spec)`, and
`Runtime`'s own comment says the orchestrator never holds a payload by design.

So on the first real generation, every chained clip would be compiled inside `submit` from a
default `ClipContext` — no `prev_clip_ending`, and a `position_in_film` the adapter has to invent.
That is precisely the fabrication of finding 2, arriving through the door the guard does not
watch, at $35-40 a film.

Ask: whoever owns generation decides how a compiled payload reaches the adapter. The two honest
shapes are a `stage()` call from the generation worker (which means the orchestrator holding a
payload, which it declined for stated reasons) or the compile step writing the payload where the
adapter can read it. Either is a decision, not a wiring detail — hence this CCR rather than a fix.

## What the pipeline does meanwhile

`pfs_pipeline.stages._compile` **defers** a chained clip instead of raising: it records the reason
on `PipelineContext.deferred_prompts` and returns an `output_ref` ending in
`stages.DEFERRED` (`"#deferred"`). Deliberately not a raise, because COMPILE is a dependency of
GENERATE and the orchestrator does not need the payload to submit — a raise stops a film that can
generate perfectly well without a *pre-compiled* prompt. Deliberately not silent, because what is
lost is real: that clip has no row in the prompt ledger and QC's metric 9 (fabricated speech in
the finished prose) has no payload to scan.

Pinned by `tests/pipeline/test_integration.py::test_a_chained_clip_is_never_compiled_before_its_predecessor_exists`
and `::test_the_compiler_itself_still_refuses_a_chained_clip` — the second one asks S5 directly, so
softening the deferral cannot quietly soften the fabrication guard with it.

Delete `stages.DEFERRED` when findings 1 and 2 land.
