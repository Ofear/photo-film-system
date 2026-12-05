"""Shared fixtures. Every test runs against fakes, a manual clock and no network."""

from __future__ import annotations

from pathlib import Path

import pytest

from pfs_orchestrator.plan import BoundaryKind, ClipPlan, FilmPlan, SegmentPlan
from pfs_orchestrator.simulation import Simulation, build_film_plan, build_simulation


@pytest.fixture
def film_plan() -> FilmPlan:
    """The reference film: 23 clips, 4 segments (`docs/08 §3`, `docs/08 §5`)."""
    return build_film_plan()


@pytest.fixture
def sim(tmp_path: Path) -> Simulation:
    sim = build_simulation(tmp_path)
    sim.start()
    return sim


@pytest.fixture
def tiny_plan() -> FilmPlan:
    """Two segments of two clips: the smallest graph with both a chain edge and a boundary."""
    return build_film_plan(clips=4, segments=2)


@pytest.fixture
def tiny_sim(tmp_path: Path, tiny_plan: FilmPlan) -> Simulation:
    sim = build_simulation(tmp_path, plan=tiny_plan)
    sim.start()
    return sim


def one_clip_plan(*, duration_s: int = 5, retry_budget: int = 2) -> FilmPlan:
    return FilmPlan(
        job_id="job-1",
        tenant_id="tenant-1",
        asset_ids=("asset-01", "asset-02"),
        segments=(
            SegmentPlan(
                segment_id="seg-1",
                ordinal=0,
                boundary_kind=BoundaryKind.CHAIN_START,
                clips=(
                    ClipPlan(
                        clip_id="clip-01",
                        ordinal=0,
                        from_asset_id="asset-01",
                        to_asset_id="asset-02",
                        duration_s=duration_s,
                        resolution="768P",
                    ),
                ),
            ),
        ),
        retry_budget=retry_budget,
    )
