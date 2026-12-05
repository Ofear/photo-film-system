"""The operator surface: job list, step DAG, drill-down, actions, replay.

The DAG in these tests is shaped like the real thing — a chained film, where clip N+1's
generation depends on clip N's chain-frame extraction, which depends on clip N's acceptance
(`docs/03 §3`). That single edge is what makes the serial constraint explicit, and it is what the
layering and critical-path assertions are actually checking.
"""

from __future__ import annotations

import pytest

from pfs_telemetry.attributes import STAGES
from pfs_telemetry.operator import (
    ACTIVE_WAITING,
    SPENDING_ACTIONS,
    ActionRequest,
    ActionResult,
    ClipDrilldown,
    CycleError,
    GenerationAttempt,
    InMemoryOperatorBackend,
    JobDag,
    JobStatus,
    JobSummary,
    OperatorAction,
    OperatorBackend,
    SpecVersion,
    StepNode,
    StepStatus,
    plan_replay,
    render_ascii,
    to_dot,
    to_json,
)


def step(step_id: str, stage: str, **overrides: object) -> StepNode:
    base: dict[str, object] = {
        "id": step_id,
        "stage": stage,
        "item_key": step_id,
        "status": StepStatus.SUCCEEDED,
    }
    return StepNode(**{**base, **overrides})  # type: ignore[arg-type]


def chained_dag() -> JobDag:
    """analysis → plan → clip 1 (submit → accept) → clip 2 (submit → accept)."""
    return JobDag(
        job_id="job-1",
        steps=(
            step("s-analysis", "analysis", duration_s=40.0),
            step("s-plan", "plan", depends_on=("s-analysis",), duration_s=12.0),
            step("c1-submit", "submit", depends_on=("s-plan",), duration_s=180.0, cost_usd=0.65),
            step("c1-accept", "accept", depends_on=("c1-submit",), duration_s=1.0),
            step(
                "c2-submit",
                "submit",
                depends_on=("c1-accept",),
                status=StepStatus.RUNNING,
                attempt=2,
                age_s=20 * 60,
                error={"failure_kind": "stalled"},
            ),
            step("c2-accept", "accept", depends_on=("c2-submit",), status=StepStatus.PENDING),
        ),
    )


# -- step and job models ------------------------------------------------------- #


def test_terminal_and_exhausted_are_distinct() -> None:
    assert step("a", "qc").is_terminal
    assert not step("a", "qc", status=StepStatus.RETRYING).is_terminal
    failed = step("a", "qc", status=StepStatus.FAILED, attempt=3, max_attempts=3)
    assert failed.retries_exhausted
    assert not step("a", "qc", status=StepStatus.FAILED, attempt=1).retries_exhausted


def test_awaiting_input_is_not_active_waiting() -> None:
    """Human gates sit indefinitely by design; counting them as starved would fire the alert on
    every job whose user went home for the weekend."""
    assert StepStatus.AWAITING_INPUT not in ACTIVE_WAITING
    assert {StepStatus.READY, StepStatus.RUNNING, StepStatus.RETRYING} == ACTIVE_WAITING


def test_job_summary_progress() -> None:
    summary = JobSummary(
        job_id="j",
        tenant_id="t",
        project_id="p",
        status=JobStatus.GENERATING,
        age_s=100.0,
        steps_total=4,
        steps_succeeded=1,
    )
    assert summary.progress == 0.25
    assert summary.model_copy(update={"steps_total": 0}).progress == 0.0


# -- the DAG ------------------------------------------------------------------- #


def test_by_id_indexes_every_step() -> None:
    assert len(chained_dag().by_id()) == 6


def test_layers_expose_the_serial_chain() -> None:
    layers = chained_dag().layers()
    assert [[s.id for s in layer] for layer in layers] == [
        ["s-analysis"],
        ["s-plan"],
        ["c1-submit"],
        ["c1-accept"],
        ["c2-submit"],
        ["c2-accept"],
    ]


def test_layers_widen_when_work_is_genuinely_parallel() -> None:
    dag = JobDag(
        job_id="job-2",
        steps=(
            step("plan", "plan"),
            step("seg1", "submit", depends_on=("plan",)),
            step("seg2", "submit", depends_on=("plan",)),
            step("seg3", "submit", depends_on=("plan",)),
        ),
    )
    assert [len(layer) for layer in dag.layers()] == [1, 3]


def test_layers_ignore_dependencies_on_unknown_steps() -> None:
    """A partial fetch (one segment's steps) must still render rather than raising."""
    dag = JobDag(job_id="j", steps=(step("a", "qc", depends_on=("not-fetched",)),))
    assert [s.id for s in dag.layers()[0]] == ["a"]


def test_a_dependency_cycle_is_surfaced_not_ignored() -> None:
    """A cycle looks identical to queue starvation from outside and is not."""
    dag = JobDag(
        job_id="j",
        steps=(
            step("a", "qc", depends_on=("b",)),
            step("b", "qc", depends_on=("a",)),
        ),
    )
    with pytest.raises(CycleError, match="can never progress"):
        dag.layers()


def test_blocked_steps_finds_the_stalled_one() -> None:
    blocked = chained_dag().blocked_steps()
    assert [s.id for s in blocked] == ["c2-submit"]


def test_blocked_steps_respects_the_threshold() -> None:
    dag = chained_dag().model_copy(update={"stall_threshold_s": 60 * 60})
    assert dag.blocked_steps() == ()


def test_critical_path_answers_which_stage_dominates_wall_clock() -> None:
    path = chained_dag().critical_path()
    assert [s.id for s in path] == [
        "s-analysis",
        "s-plan",
        "c1-submit",
        "c1-accept",
        "c2-submit",
        "c2-accept",
    ]


def test_critical_path_picks_the_longest_branch() -> None:
    dag = JobDag(
        job_id="j",
        steps=(
            step("plan", "plan", duration_s=1.0),
            step("fast", "submit", depends_on=("plan",), duration_s=2.0),
            step("slow", "submit", depends_on=("plan",), duration_s=300.0),
        ),
    )
    assert [s.id for s in dag.critical_path()] == ["plan", "slow"]


def test_critical_path_of_an_empty_dag_is_empty() -> None:
    assert JobDag(job_id="j", steps=()).critical_path() == ()


def test_summary_counts_group_by_status() -> None:
    assert chained_dag().summary_counts() == {"succeeded": 4, "running": 1, "pending": 1}


# -- renderers ----------------------------------------------------------------- #


def test_render_ascii_marks_the_stalled_step() -> None:
    rendered = render_ascii(chained_dag())
    assert "job job-1" in rendered
    assert "layer 0" in rendered
    assert "STALLED 20m" in rendered
    assert "error=stalled" in rendered


def test_render_ascii_uses_one_glyph_per_status() -> None:
    """Single characters so a 23-clip job fits on a screen."""
    rendered = render_ascii(chained_dag())
    assert "+ analysis" in rendered
    assert "> submit" in rendered


def test_to_dot_highlights_what_needs_attention() -> None:
    dot = to_dot(chained_dag())
    assert dot.startswith('digraph "job_job-1" {')
    assert '"c1-accept" -> "c2-submit";' in dot
    assert "#fff3cd" in dot  # the stalled step is filled
    assert "#d4edda" in dot  # succeeded steps are filled
    assert dot.rstrip().endswith("}")


def test_to_dot_marks_a_failed_step() -> None:
    dag = JobDag(job_id="j", steps=(step("a", "qc", status=StepStatus.FAILED),))
    assert "#f8d7da" in to_dot(dag)


def test_to_json_precomputes_the_layout_for_the_web_app() -> None:
    """Two implementations of the DAG layout is two bugs, so S10 gets the layers."""
    payload = to_json(chained_dag())
    assert payload["job_id"] == "job-1"
    assert payload["blocked"] == ["c2-submit"]
    assert len(payload["layers"]) == 6
    assert payload["layers"][0][0]["stage"] == "analysis"
    assert payload["counts"]["succeeded"] == 4
    assert payload["critical_path"][0] == "s-analysis"


# -- clip drill-down ----------------------------------------------------------- #


def drilldown() -> ClipDrilldown:
    return ClipDrilldown(
        clip_id="clip-07",
        ordinal=7,
        status="accepted",
        spec_versions=(
            SpecVersion(version=1, created_by="planner", device_family="object_occlusion"),
            SpecVersion(version=2, created_by="repair:frame_edge_entry", device_family="object_occlusion"),
            SpecVersion(version=3, created_by="user", device_family="object_occlusion"),
        ),
        attempts=(
            GenerationAttempt(
                attempt=1,
                generation_id="gen-1",
                spec_version=1,
                model_id="minimax-h3",
                status="succeeded",
                cost_usd=0.65,
                billable=True,
                qc_verdict="repair",
                qc_metrics={"m_join": 8.4},
            ),
            GenerationAttempt(
                attempt=2,
                generation_id="gen-2",
                spec_version=2,
                model_id="minimax-h3",
                status="failed",
                failure_kind="balance",
            ),
            GenerationAttempt(
                attempt=3,
                generation_id="gen-3",
                spec_version=2,
                model_id="minimax-h3",
                status="succeeded",
                cost_usd=0.65,
                billable=True,
                qc_verdict="pass",
            ),
        ),
    )


def test_drilldown_totals_the_spend_including_rejected_attempts() -> None:
    assert drilldown().total_cost_usd == pytest.approx(1.30)
    assert drilldown().billable_attempts == 2


def test_drilldown_exposes_the_repair_provenance() -> None:
    """The 2am question is not "what is the prompt" but "which revision is running, and who
    made it"."""
    assert drilldown().repair_rules_tried == ("frame_edge_entry",)


def test_drilldown_carries_no_prompt_text() -> None:
    """The operator view has broad internal access; prompts are personal data (`docs/05 §4`)."""
    dumped = drilldown().model_dump_json()
    assert "prompt" not in dumped


# -- actions ------------------------------------------------------------------- #


def test_an_action_requires_an_actor_and_a_reason() -> None:
    """Force-accepting overrides QC and refunding moves money; both get done in a hurry and
    both are indefensible three months later without attribution."""
    for actor, reason in ((" ", "because"), ("ops@pfs", "  ")):
        with pytest.raises(ValueError, match="actor and reason"):
            ActionRequest(
                action=OperatorAction.PAUSE_JOB, job_id="j", actor=actor, reason=reason
            )


def test_step_scoped_actions_require_a_step_id() -> None:
    for action in (
        OperatorAction.RETRY_STEP,
        OperatorAction.SKIP_STEP,
        OperatorAction.RESUBMIT_EXTERNAL_TASK,
    ):
        with pytest.raises(ValueError, match="requires step_id"):
            ActionRequest(action=action, job_id="j", actor="ops", reason="stalled")


def test_force_accept_requires_a_clip_and_refund_requires_credits() -> None:
    with pytest.raises(ValueError, match="requires clip_id"):
        ActionRequest(
            action=OperatorAction.FORCE_ACCEPT_CLIP, job_id="j", actor="ops", reason="ok"
        )
    with pytest.raises(ValueError, match="requires credits"):
        ActionRequest(
            action=OperatorAction.REFUND_CREDITS, job_id="j", actor="ops", reason="goodwill"
        )


def test_spending_actions_are_flagged_so_the_ui_can_warn() -> None:
    """Attempt-based billing means an operator retry is a charge (`CLAUDE.md` rule 7)."""
    retry = ActionRequest(
        action=OperatorAction.RETRY_STEP,
        job_id="j",
        actor="ops",
        reason="provider recovered",
        step_id="c2-submit",
    )
    pause = ActionRequest(
        action=OperatorAction.PAUSE_JOB, job_id="j", actor="ops", reason="investigating"
    )
    assert retry.will_spend
    assert not pause.will_spend
    assert {
        OperatorAction.RETRY_STEP,
        OperatorAction.RESUBMIT_EXTERNAL_TASK,
    } == SPENDING_ACTIONS


def test_the_backend_satisfies_the_protocol() -> None:
    assert isinstance(InMemoryOperatorBackend(), OperatorBackend)


def test_the_backend_records_an_audit_trail() -> None:
    summary = JobSummary(
        job_id="job-1", tenant_id="t", project_id="p", status=JobStatus.GENERATING, age_s=1.0
    )
    backend = InMemoryOperatorBackend(jobs=[summary], dags=[chained_dag()], clips=[drilldown()])
    request = ActionRequest(
        action=OperatorAction.PAUSE_JOB, job_id="job-1", actor="ops", reason="investigating"
    )
    result = backend.apply(request)
    assert isinstance(result, ActionResult)
    assert result.accepted
    assert backend.applied == [request]
    assert backend.job_dag("job-1").job_id == "job-1"
    assert backend.clip_drilldown("clip-07").ordinal == 7


def test_the_backend_refuses_an_action_against_an_unknown_job() -> None:
    backend = InMemoryOperatorBackend()
    result = backend.apply(
        ActionRequest(action=OperatorAction.PAUSE_JOB, job_id="ghost", actor="ops", reason="x")
    )
    assert not result.accepted
    assert "unknown job" in result.detail
    assert backend.applied == []


def test_job_list_sorts_oldest_first_and_can_filter_to_stalled() -> None:
    young = JobSummary(
        job_id="young", tenant_id="t", project_id="p", status=JobStatus.GENERATING, age_s=10.0
    )
    old = JobSummary(
        job_id="old",
        tenant_id="t",
        project_id="p",
        status=JobStatus.GENERATING,
        age_s=9_000.0,
        stalled=True,
        stalled_reason="oldest ready step 20m",
    )
    backend = InMemoryOperatorBackend(jobs=[young, old])
    assert [j.job_id for j in backend.list_jobs()] == ["old", "young"]
    assert [j.job_id for j in backend.list_jobs(stalled_only=True)] == ["old"]


# -- replay -------------------------------------------------------------------- #


def test_replay_reuses_everything_before_the_cutoff() -> None:
    plan = plan_replay(chained_dag(), from_stage="submit", stage_order=STAGES)
    assert plan.reused_step_ids == ("s-analysis", "s-plan")
    assert plan.from_stage == "submit"


def test_replay_reruns_downstream_of_a_rerun_step() -> None:
    """Their `input_hash` changes when their input does, so the idempotency cache would miss
    anyway — and a plan that under-quotes the spend is the one direction a cost estimate must
    never be wrong in."""
    plan = plan_replay(chained_dag(), from_stage="submit", stage_order=STAGES)
    assert set(plan.rerun_step_ids) == {"c1-submit", "c1-accept", "c2-submit", "c2-accept"}


def test_replay_from_the_first_stage_reruns_the_whole_film() -> None:
    plan = plan_replay(chained_dag(), from_stage="analysis", stage_order=STAGES)
    assert plan.reused_step_ids == ()
    assert len(plan.rerun_step_ids) == 6


def test_replay_estimates_the_spend_and_flags_a_free_replay() -> None:
    dag = chained_dag()
    costed = plan_replay(dag, from_stage="submit", stage_order=STAGES, cost_per_rerun_usd=0.65)
    assert costed.estimated_spend_usd == pytest.approx(2.60)
    assert not costed.is_free
    assert plan_replay(dag, from_stage="submit", stage_order=STAGES).is_free


def test_replay_rejects_a_stage_outside_the_supplied_order() -> None:
    with pytest.raises(ValueError, match="not in the supplied stage order"):
        plan_replay(chained_dag(), from_stage="teleport", stage_order=STAGES)
