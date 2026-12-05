"""The state that flows between stages.

`StageWork.__call__(step_stage, item_key) -> str` is a deliberately narrow port: it returns an
`output_ref` string and nothing else. That is right for the orchestrator — it should not know what
a stage produced — but it means the *products* have to live somewhere, because stage ④ needs the
analyses stage ② made.

This is that somewhere, and keeping it a plain mutable object rather than threading it through the
port is the honest trade. The alternative is widening `StageWork` until the orchestrator carries
every section's types, which is exactly the coupling `docs/08 §1` exists to prevent.

One consequence worth stating: this object is per-job and NOT durable. A worker that dies mid-job
loses it, and the orchestrator's own step records are what survive. That is a real gap for
AC-M1-06 (resumability with zero duplicated spend) — resuming a job whose context is gone would
re-run the deterministic stages, which cost nothing in credits but are not free in time. Making it
durable means persisting each product under its `output_ref`, which is what `Storage` is for and
what Wave 3's next step should do.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Any


@dataclass
class PipelineContext:
    """Products of the deterministic stages, keyed the way the consuming stage asks for them."""

    #: ① ingest -> the normalized assets and their anchors, by asset_id.
    assets: dict[str, Any] = field(default_factory=dict)
    anchors: dict[str, Path] = field(default_factory=dict)

    #: ② understand -> one PhotoAnalysis per INGEST asset_id, and `PhotoAnalysis.asset_id` is
    #: that same id: `PhotoAnalyzer.analyze` takes it explicitly now, so nothing in this package
    #: has to translate between two id spaces. The `analysis_ids` bridge that used to live here
    #: is gone with the defect it worked around.
    analyses: dict[str, Any] = field(default_factory=dict)

    #: ③ curate -> the CurationResult for the whole film.
    curation: Any = None

    #: ④-⑦ story/beats/transitions -> the planned film.
    film_plan: Any = None

    #: The `pfs_planning.PlanRequest` that produced `film_plan`, kept rather than discarded.
    #:
    #: A re-plan at Gate B is the same request with the user's `photo_order` and `join_choices`
    #: substituted (`docs/ccr/api-storyboard-editing-needs-a-replan-port.md`), and the other
    #: fields -- the curated `PhotoFacts`, the beat grid, the capabilities, the target runtime,
    #: the policy pack -- are not recoverable from the plan it produced. Re-deriving them would
    #: mean re-running analysis to answer an edit, and re-deriving them *differently* would mean
    #: a re-plan quietly answering a question nobody asked.
    plan_request: Any = None

    #: ⑧ compile -> one ModelPayload per clip_id. The orchestrator never holds these: it submits
    #: a `ClipSpec` and a payload is prose, which is S5's alone.
    payloads: dict[str, Any] = field(default_factory=dict)

    #: ⑧, the clips whose prose could not be written yet, and why. A CHAINED clip's opening must
    #: be described from the previous clip's real ending, and nothing in the system produces that
    #: description -- so every clip but a segment head lands here. Recorded rather than dropped:
    #: an empty prompt ledger with no reason attached looks like a bug in the ledger.
    #: `docs/ccr/a-chained-clip-can-never-be-compiled.md`.
    deferred_prompts: dict[str, str] = field(default_factory=dict)

    #: ⑩ qc -> the last report per clip_id, so a repair can read what failed.
    reports: dict[str, Any] = field(default_factory=dict)

    #: ⑪-⑫ the assembled master and its renditions.
    master: Path | None = None
    renditions: tuple[Any, ...] = ()

    #: Orchestrator clip ids, in film order. The bridge between two different `FilmPlan` types
    #: that happen to share a name: the PLANNER emits `PlannedClip`s with an ordinal and no id,
    #: because ids belong to whoever owns the step graph, and that is the ORCHESTRATOR. Set by
    #: `compose.translate_plan`, which is the only place the two vocabularies meet.
    clip_order: list[str] = field(default_factory=list)

    def clip_index(self, clip_id: str) -> int | None:
        """Position of an orchestrator clip id in the planner's clip list, or None."""
        try:
            return self.clip_order.index(clip_id)
        except ValueError:
            return None

    def require(self, name: str) -> Any:
        """Fetch a product a later stage depends on, failing loudly if the stage that makes it
        has not run.

        A stage reading `None` and carrying on is how a film ends up assembled from nothing —
        which looks like success. The orchestrator's dependency graph should make this
        unreachable; this is the assertion that says so out loud rather than trusting it.
        """
        value = getattr(self, name)
        if value is None or (isinstance(value, dict) and not value):
            raise RuntimeError(
                f"pipeline stage needs {name!r}, which no earlier stage produced — "
                "the step graph and this dispatch disagree about ordering"
            )
        return value
