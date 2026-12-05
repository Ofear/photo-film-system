"""Fixtures for the S9 suite.

Everything is deterministic: a `FixedClock` that only moves when a test moves it, sequential ids,
and in-memory repositories. A test that passes once passes always — the same rule the contract
fakes are held to (`pfs_contracts.fakes`).

The seeder writes the read models other sections own (curation, storyboard, jobs, escalations,
renders) directly into their repositories. That is what those ports are for: S9 projects them, it
does not produce them.
"""

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import dataclass

import pytest
from fastapi.testclient import TestClient

from pfs_api import create_app
from pfs_api.billing.subscriptions import Subscription, SubscriptionStatus
from pfs_api.clock import FixedClock
from pfs_api.container import Container, postgres_container
from pfs_api.identity import Role, TenantScope, User
from pfs_api.records import (
    AssetRecord,
    ClipPlanRecord,
    ClipRunStatus,
    ClipStatusRecord,
    CurationRecord,
    DeviceOptionRecord,
    EscalationOption,
    EscalationRecord,
    JobRecord,
    JobStatus,
    OccluderView,
    ProjectRecord,
    ProjectStatus,
    QCMetricRecord,
    RenditionRecord,
    SegmentRecord,
    StoryboardRecord,
    ViolationRecord,
)
from pfs_contracts.domain import PolicyFlag, Severity, Tone

from .dbsupport import (
    DATABASE_MARKS,
    SKIP_REASON,
    admin_dsn,
    create_test_database,
    database_available,
    drop_test_database,
    truncate_everything,
)

#: 6 clips x 5s at 2K. The 2K multiplier is the derived quotient $0.13/$0.08 = 1.625, so one attempt
#: at one clip costs ceil(5 x 1.625) = 9 credits and one full pass over the route costs 54.
CLIP_COUNT = 6
CLIP_DURATION_S = 5
CREDITS_PER_CLIP_2K = 9
CREDITS_PER_CLIP_DRAFT = 5
FIRST_PASS_CREDITS = CLIP_COUNT * CREDITS_PER_CLIP_2K  # 54
CEILING_AT_2 = FIRST_PASS_CREDITS * 2  # 108
SEGMENT_CEILING_AT_2 = 3 * CREDITS_PER_CLIP_2K * 2  # 54 — the first segment holds 3 clips

#: The device catalogue a seeded storyboard offers, standing in for what S4 will supply. Four rows
#: is enough to test the API's job, which is to hand the list over unfiltered: one identity-safe
#: occluder, one that is not, a hard cut's alternative, and **one banned row** — banned devices are
#: still selectable and carry the loudest warning (`AC-M2-18`), so a fixture without one could not
#: catch this section quietly filtering them out.
DEVICE_CATALOGUE: tuple[DeviceOptionRecord, ...] = (
    DeviceOptionRecord(
        device_id="cloth_billow",
        family="object_occlusion",
        occluder_kind="cloth",
        identity_safe=True,
        requires=["fabric"],
        warning="needs fabric the two photos actually contain",
        freeze_risk="low",
    ),
    DeviceOptionRecord(
        device_id="walk_through",
        family="continuous_travel",
        occluder_kind="architectural_edge",
        identity_safe=True,
        requires=["two_interior_locations"],
        warning="two OUTDOOR locations cannot be joined by walking through a door",
        freeze_risk="low",
    ),
    DeviceOptionRecord(
        device_id="whip_pan",
        family="camera_motion",
        occluder_kind="motion_blur",
        requires=["motivating_gesture"],
        warning="needs a visible person to motivate the look — an eyeline, never speech",
    ),
    DeviceOptionRecord(
        device_id="confetti_particles",
        family="particle",
        occluder_kind="particle",
        banned=True,
        dissolve_risk="high",
        warning=(
            "THIS PRODUCES THE POWERPOINT DISSOLVE. Particles leave gaps, so both scenes stay "
            "visible through the transition. Selectable, and it is your call."
        ),
    ),
)


@pytest.fixture
def clock() -> FixedClock:
    return FixedClock()


@pytest.fixture
def container(clock: FixedClock) -> Container:
    return Container(clock=clock)


@pytest.fixture
def client(container: Container) -> TestClient:
    return TestClient(create_app(container))


@dataclass
class Actor:
    tenant_id: str
    user_id: str
    token: str

    @property
    def headers(self) -> dict[str, str]:
        return {"Authorization": f"Bearer {self.token}"}

    @property
    def scope(self) -> TenantScope:
        return TenantScope(tenant_id=self.tenant_id)


@pytest.fixture
def acme(container: Container) -> Actor:
    tenant, user = container.provision(tenant_name="Acme", email="owner@acme.test", token="tok-a")
    return Actor(tenant_id=tenant.id, user_id=user.id, token="tok-a")


@pytest.fixture
def rival(container: Container) -> Actor:
    """A second tenant. Exists so isolation is asserted, not assumed."""
    tenant, user = container.provision(tenant_name="Rival", email="owner@rival.test", token="tok-b")
    return Actor(tenant_id=tenant.id, user_id=user.id, token="tok-b")


@pytest.fixture
def supporter(container: Container, acme: Actor) -> Actor:
    """Support staff inside Acme's tenant — the only role that may issue goodwill adjustments."""
    user = container.users.put(
        User(
            id=container.ids.next("usr"),
            tenant_id=acme.tenant_id,
            email="help@acme.test",
            role=Role.SUPPORT,
        )
    )
    container.tokens.issue("tok-s", user)
    return Actor(tenant_id=user.tenant_id, user_id=user.id, token="tok-s")


@dataclass
class Seeder:
    container: Container

    def project(
        self, actor: Actor, *, status: ProjectStatus = ProjectStatus.PLANNING
    ) -> ProjectRecord:
        return self.container.projects.put(
            ProjectRecord(
                id=self.container.ids.next("prj"),
                tenant_id=actor.tenant_id,
                name="Rosh Hashanah 2026",
                policy_pack_id="default",
                target_runtime_s=165,
                status=status,
                created_at=self.container.clock.now(),
                created_by=actor.user_id,
            )
        )

    def assets(self, actor: Actor, project_id: str, count: int = 4) -> list[AssetRecord]:
        out: list[AssetRecord] = []
        for i in range(count):
            excluded = i == count - 1
            out.append(
                self.container.assets.put(
                    AssetRecord(
                        id=f"{project_id}-ast{i}",
                        tenant_id=actor.tenant_id,
                        project_id=project_id,
                        thumbnail_key=f"{actor.tenant_id}/{project_id}/anchors/ast{i}_16x9.png",
                        people_count=3,
                        faces_visible=True,
                        setting="production_hall",
                        tone=Tone.CEREMONIAL if excluded else Tone.CELEBRATORY,
                        quality_score=0.82,
                        policy_flags=(
                            [
                                PolicyFlag(
                                    rule_id="P-memorial",
                                    severity=Severity.BLOCKING,
                                    reason="excluded - appears to be a memorial ceremony",
                                    auto_excluded=True,
                                )
                            ]
                            if excluded
                            else []
                        ),
                    )
                )
            )
        return out

    def curation(self, actor: Actor, project_id: str, assets: list[AssetRecord]) -> CurationRecord:
        return self.container.curation.put(
            CurationRecord(
                project_id=project_id,
                tenant_id=actor.tenant_id,
                selected_asset_ids=[a.id for a in assets if not a.policy_flags],
                excluded_asset_ids=[a.id for a in assets if a.policy_flags],
            )
        )

    def storyboard(
        self,
        actor: Actor,
        project_id: str,
        *,
        clips: int = CLIP_COUNT,
        resolution: str = "2K",
        validation: list[ViolationRecord] | None = None,
        devices: list[DeviceOptionRecord] | None = None,
    ) -> StoryboardRecord:
        # A real chain: `clips` joins over `clips + 1` DISTINCT photos. It used to cycle
        # `ast{i % 3}`, which made photo `ast0` appear at three positions of one route — a shape
        # no route can have (a running order is a permutation) and one the storyboard editor
        # cannot reorder, because a repeated photo has no single position to move.
        photos = [f"{project_id}-ast{i}" for i in range(clips + 1)]
        plans = [
            ClipPlanRecord(
                clip_id=f"clip{i:02d}",
                ordinal=i,
                duration_s=CLIP_DURATION_S,
                resolution=resolution,
                from_photo=photos[i],
                to_photo=photos[i + 1],
                role="body",
                device_family="object_occlusion" if i % 2 else "continuous_travel",
                device_id="cloth_billow" if i % 2 else "walk_through",
                beat="a white visitor coat sweeps across the lens",
                compiled_prompt="...",
                occluder=OccluderView(
                    kind="cloth",
                    source_object="white visitor coat",
                    entry="from_frame_edge",
                    brightness_class="bright",
                ),
            )
            for i in range(clips)
        ]
        half = max(1, clips // 2)
        return self.container.storyboards.put(
            StoryboardRecord(
                project_id=project_id,
                tenant_id=actor.tenant_id,
                clips=plans,
                segments=[
                    SegmentRecord(ordinal=0, clip_ids=[c.clip_id for c in plans[:half]]),
                    SegmentRecord(ordinal=1, clip_ids=[c.clip_id for c in plans[half:]]),
                ],
                validation=list(validation or []),
                retry_factor=1.6,
                devices=list(devices) if devices is not None else list(DEVICE_CATALOGUE),
            )
        )

    def subscribe(self, actor: Actor, plan_id: str = "studio", *, grant: bool = True) -> None:
        self.container.credits.subscribe(actor.scope, plan_id, grant_allowance=grant)

    def lapse_subscription(self, actor: Actor) -> Subscription:
        sub = self.container.subscriptions.get(actor.scope)
        assert sub is not None
        sub.status = SubscriptionStatus.CANCELLED
        return self.container.subscriptions.put(sub)

    def job(
        self,
        actor: Actor,
        project_id: str,
        *,
        status: JobStatus = JobStatus.GENERATING,
        ceiling_credits: int = CEILING_AT_2,
    ) -> JobRecord:
        job_id = self.container.ids.next("job")
        return self.container.jobs.put(
            JobRecord(
                id=job_id,
                tenant_id=actor.tenant_id,
                project_id=project_id,
                status=status,
                created_at=self.container.clock.now(),
                draft=False,
                retry_budget_per_clip=2,
                ceiling_credits=ceiling_credits,
                clips=[
                    ClipStatusRecord(
                        clip_id="clip00",
                        status=ClipRunStatus.ACCEPTED,
                        attempt=1,
                        preview_key=f"{actor.tenant_id}/{project_id}/gen/clip00/1.mp4",
                        contact_sheet_key=f"{actor.tenant_id}/{project_id}/qc/clip00/1/contact.jpg",
                        qc_verdict="pass",
                        qc_metrics=[
                            QCMetricRecord(
                                name="join",
                                value=3.1,
                                threshold=4.0,
                                passed=True,
                                severity="cosmetic",
                            )
                        ],
                    ),
                    ClipStatusRecord(clip_id="clip01", status=ClipRunStatus.GENERATING, attempt=2),
                    ClipStatusRecord(clip_id="clip02", status=ClipRunStatus.ESCALATED, attempt=3),
                ],
            )
        )

    def escalation(self, actor: Actor, job_id: str, clip_id: str = "clip02") -> EscalationRecord:
        return self.container.escalations.put(
            EscalationRecord(
                clip_id=clip_id,
                tenant_id=actor.tenant_id,
                job_id=job_id,
                explanation="the last 2.7 seconds are frozen",
                contact_sheet_key=f"{actor.tenant_id}/qc/{clip_id}/3/contact.jpg",
                options=[
                    EscalationOption(
                        device_family="continuous_travel",
                        description="walk through the doorway instead of sweeping the coat",
                        credit_cost=8,
                    )
                ],
            )
        )

    def rendition(self, actor: Actor, job_id: str) -> RenditionRecord:
        return self.container.renditions.put(
            RenditionRecord(
                tenant_id=actor.tenant_id,
                job_id=job_id,
                resolution="2K",
                bitrate_kbps=12000,
                codec="h264",
                storage_key=f"{actor.tenant_id}/renders/{job_id}/master.mp4",
                kind="master",
            )
        )


@pytest.fixture
def seed(container: Container) -> Seeder:
    return Seeder(container=container)


@dataclass
class Ready:
    """A project through Gate A with a storyboard waiting — the state before the paywall."""

    project_id: str
    actor: Actor


@pytest.fixture
def ready(container: Container, seed: Seeder, acme: Actor, client: TestClient) -> Ready:
    project = seed.project(acme, status=ProjectStatus.PLANNING)
    assets = seed.assets(acme, project.id)
    seed.curation(acme, project.id, assets)
    seed.storyboard(acme, project.id)
    response = client.post(
        f"/api/v1/projects/{project.id}/curation", json={}, headers=acme.headers
    )
    assert response.status_code == 200, response.text
    return Ready(project_id=project.id, actor=acme)


# --------------------------------------------------------------------------- #
# The database tier. Nothing here runs unless a test asks for it, and nothing
# here is autouse — the default `container` fixture above stays in memory.
# --------------------------------------------------------------------------- #


@pytest.fixture(scope="session")
def database() -> Iterator[str]:
    """A throwaway database, migrated from nothing, dropped at the end of the session.

    Session-scoped because creating a database and running five migrations costs about a second and
    nothing in the tier depends on a *fresh schema* per test — only on fresh rows, which
    `clean_database` gives.
    """
    if not database_available:
        pytest.skip(SKIP_REASON)
    create_test_database()
    try:
        yield admin_dsn()
    finally:
        drop_test_database()


@pytest.fixture
def clean_database(database: str) -> str:
    """The same database with every table emptied, so tests cannot see each other's rows."""
    truncate_everything()
    return database


@pytest.fixture
def pg_container(clean_database: str, clock: FixedClock) -> Iterator[Container]:
    """A `Container` whose fifteen repositories are Postgres tables, on the same `FixedClock`.

    `apply_migrations=False`: the session fixture already ran them, and a per-test schema check
    would be four round trips for nothing.
    """
    built = postgres_container(clean_database, clock=clock, apply_migrations=False)
    try:
        yield built
    finally:
        if built.db is not None:
            built.db.close()


@pytest.fixture(
    params=[
        pytest.param("memory", id="memory"),
        pytest.param("postgres", id="postgres", marks=DATABASE_MARKS),
    ]
)
def any_container(request: pytest.FixtureRequest, clock: FixedClock) -> Container:
    """In-memory and Postgres, one test body.

    This is the repo's own rule applied to persistence: "the real implementation passes the *same*
    suite as the fake" (`CLAUDE.md`). Any test using this fixture runs twice, and the `postgres`
    parameter skips rather than fails when there is no server.
    """
    if request.param == "memory":
        return Container(clock=clock)
    return request.getfixturevalue("pg_container")  # type: ignore[no-any-return]
