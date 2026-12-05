"""`engine_container` — the one call that makes a pressed button reach the engine.

Before it, a user could complete every screen and no film would exist: `RecordingJobLauncher`
*"records launches instead of running them"* and `LocalReplanner` applied a Gate B edit without a
planner. This file pins the swap, and pins what it deliberately does NOT do.
"""

from __future__ import annotations

import pytest

from pfs_api.container import Container, engine_container
from pfs_api.memory import LocalReplanner, RecordingJobLauncher


class _Runtimes:
    """A `RuntimeSource` that would answer, if anything asked it to."""

    def __init__(self) -> None:
        self.asked: list[object] = []

    def runtime_for(self, request):
        self.asked.append(request)
        raise AssertionError("nothing in this file should launch a film")


def test_the_default_container_still_records_instead_of_running() -> None:
    """The fast suite must keep its fakes. 467 API tests run against them, and none of them wants
    a real orchestrator, a video model or a credit ledger."""
    base = Container()
    assert isinstance(base.launcher, RecordingJobLauncher)
    assert isinstance(base.replanner, LocalReplanner)


def test_it_swaps_exactly_the_two_engine_ports_and_nothing_else() -> None:
    """A builder that quietly replaced a repository as well would move persistence behind a name
    that says nothing about it."""
    from pfs_pipeline import InMemoryPlanRequests, OrchestratorJobLauncher, PipelineReplanner

    base = Container()
    wired = engine_container(
        base, runtimes=_Runtimes(), plan_requests=InMemoryPlanRequests()
    )

    assert isinstance(wired.launcher, OrchestratorJobLauncher)
    assert isinstance(wired.replanner, PipelineReplanner)
    # Every other port is the SAME OBJECT, not merely an equal one: a copy would give two halves
    # of one request different in-memory stores.
    for name in ("projects", "assets", "storyboards", "gates", "jobs", "ledger", "tokens"):
        assert getattr(wired, name) is getattr(base, name), name
    assert base.launcher is not wired.launcher, "the original container must not be mutated"


def test_the_real_ports_satisfy_the_protocols_the_api_declares() -> None:
    """The seam this whole exercise was about. `pfs_api` declares the port; `pfs_pipeline`
    implements it; neither imports the other's internals."""
    from pfs_api.repositories import JobLauncher, Replanner
    from pfs_pipeline import InMemoryPlanRequests, OrchestratorJobLauncher, PipelineReplanner

    assert isinstance(OrchestratorJobLauncher(runtimes=_Runtimes()), JobLauncher)
    assert isinstance(PipelineReplanner(requests=InMemoryPlanRequests()), Replanner)


def test_a_replan_for_an_unknown_project_is_refused_not_answered_empty() -> None:
    """An empty storyboard is indistinguishable from a film the user deleted every photo from, so
    the missing-inputs case has to raise."""
    from pfs_pipeline import InMemoryPlanRequests, PipelineReplanner
    from pfs_pipeline.replan import UnknownProject

    replanner = PipelineReplanner(requests=InMemoryPlanRequests())
    with pytest.raises(UnknownProject):
        replanner.requests.request_for("t_nobody", "prj_nothing")
