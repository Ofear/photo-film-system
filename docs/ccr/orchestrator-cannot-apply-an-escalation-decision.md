# CCR — the orchestrator has no path for either escalation decision

**Filed by:** S13 · Pipeline (the composition root)
**Against:** `src/pfs_orchestrator/state.py` (`STEP_TRANSITIONS`),
`src/pfs_orchestrator/scheduler.py`, `src/pfs_orchestrator/handlers.py::handle_assemble`
**Status:** OPEN. Blocks the real `JobLauncher.resolve_escalation`, which refuses rather than
pretending.
**Kind:** missing capability. `AC-G-04` depends on it.

## The ask the API makes

`POST /jobs/{jobId}/clips/{clipId}/escalation` is the one free write past the paywall, and its
whole reason for existing is that before it, a user had to *pay* (`regenerateClip`) to say "this
clip is fine". Two legal decisions, `accept_as_is` and `drop_clip`, and the route's own docstring:
*"Either decision un-pauses the job: this is the decision its state machine was waiting on."*

It then calls `JobLauncher.resolve_escalation(resolution)`. The orchestrator can honour neither.

## `accept_as_is` — no edge, and the one that would work is forbidden

`STEP_TRANSITIONS[ESCALATED] == {READY}`. A QC step returned to `ready` re-runs `handle_qc`, which
asks S7 to measure the same file and gets the same verdict, which escalates again. There is no
"accepted despite the measurement" state.

The obvious shortcut is barred by the decision's own contract. `EscalationResolution`: *"The QC
verdict itself is **not** rewritten to `pass` — the clip was accepted despite the measurement, and
erasing it would erase why the decision was needed."* So a `QCJudge` wrapper that returned PASS for
an accepted clip is not an implementation of this, it is the deletion of the evidence.

This is not a hypothetical requirement. `AC-G-04` keeps `clip_14` (41% frozen) and `clip_16b`
(0.67s of full black) in the reference film precisely because a human looked at them and accepted
them.

**Ask:** an affordance on `Scheduler` — something like
`accept_escalated(clip_id, attempt, *, actor, justification)` — that moves the escalated QC step to
`succeeded` with the take's `output_ref`, records who accepted it, and leaves the report's verdict
untouched. That needs a new edge `ESCALATED -> SUCCEEDED`, which S6 should add rather than a
consumer working around: the edge carries the guarantee that the accepted `output_ref` is the take
that was actually judged, and only S6 can promise that.

## `drop_clip` — assembly requires every clip

`handle_assemble` walks `rt.plan.clips` and raises if any clip's QC step has no `output_ref`, with
the reason stated: *"A film quietly short one clip is the worst possible output: it looks
finished."* That is right, and it means a *deliberately* dropped clip cannot be expressed at all.
The API meanwhile sets the clip to `rejected` and treats it as settled, so the two sections
disagree about whether the film can be finished.

**Ask:** a way for the plan or the job to carry "this clip is dropped by decision", so assembly
skips exactly those and still fails loudly on a clip that is merely missing. The distinction is the
whole value: a dropped clip is a decision on the record, an absent one is a bug.

## What the launcher does meanwhile

`pfs_pipeline.launch.OrchestratorJobLauncher.resolve_escalation` records the resolution and then
raises `EscalationUnsupported` naming this file. Loud rather than quiet, because the alternative is
a job that reports itself un-paused to the user and will never move again.

The API's own writes all happen *before* that call (`routers/jobs.py`), so the ledger row, the
resolution record and the clip status are consistent; what the caller gets is a 500 instead of a
200 on a film that cannot proceed. Pinned by
`tests/pipeline/test_launch.py::test_an_escalation_decision_is_refused_and_kept`.
