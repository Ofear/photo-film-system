"""The whole first film, over HTTP, and then a restart.

Every other database test asserts a repository behaves. This one asserts the thing the repositories
were for: that a film in progress is still there after the process that started it is gone. It is
the reason the section stopped being in-memory, so it gets its own file.

The restart is real, not simulated. A second `postgres_container` is built on the same DSN with a
fresh `IdFactory`, a fresh `TokenStore` and fresh connections, and the second app is asked the same
questions as the first. Nothing is carried over in Python.
"""

from __future__ import annotations

from collections.abc import Iterator

import pytest
from fastapi.testclient import TestClient

from pfs_api import create_app
from pfs_api.clock import FixedClock
from pfs_api.container import Container, postgres_container
from pfs_api.records import JobStatus, ProjectStatus

from .conftest import CEILING_AT_2, CLIP_COUNT, Actor, Seeder
from .dbsupport import DATABASE_MARKS, admin_dsn

pytestmark = DATABASE_MARKS


@pytest.fixture
def restarted(clean_database: str, clock: FixedClock) -> Iterator[Container]:
    """A second container on the same database. This is the "restart" the tests below assert on."""
    built = postgres_container(clean_database, clock=clock, apply_migrations=False)
    try:
        yield built
    finally:
        if built.db is not None:
            built.db.close()


@pytest.fixture
def filmed(pg_container: Container) -> tuple[Actor, str, str]:
    """A project taken through the whole paid path against Postgres.

    Provision -> POST /projects -> seed the read models other sections own -> Gate A -> subscribe
    -> Gate B with an explicit retry cap -> POST /jobs. Returns the actor, the project and the job.
    """
    client = TestClient(create_app(pg_container))
    seed = Seeder(container=pg_container)
    tenant, user = pg_container.provision(
        tenant_name="Acme", email="owner@acme.test", token="tok-a"
    )
    actor = Actor(tenant_id=tenant.id, user_id=user.id, token="tok-a")

    created = client.post(
        "/api/v1/projects",
        json={
            "name": "Rosh Hashanah 2026",
            "target_runtime_s": 165,
            "rights_attested": True,
        },
        headers=actor.headers,
    )
    assert created.status_code == 201, created.text
    project_id = created.json()["id"]

    # S2/S3/S4 write these; S9 projects them. Seeded directly, which is what the ports are for.
    assets = seed.assets(actor, project_id)
    seed.curation(actor, project_id, assets)
    seed.storyboard(actor, project_id)

    gate_a = client.post(
        f"/api/v1/projects/{project_id}/curation", json={}, headers=actor.headers
    )
    assert gate_a.status_code == 200, gate_a.text

    seed.subscribe(actor, "studio")
    gate_b = client.post(
        f"/api/v1/projects/{project_id}/storyboard",
        json={"retry_budget_per_clip": 2},
        headers=actor.headers,
    )
    assert gate_b.status_code == 200, gate_b.text

    job = client.post(
        "/api/v1/jobs",
        json={"project_id": project_id, "draft": False},
        headers=actor.headers,
    )
    assert job.status_code == 202, job.text
    return actor, project_id, job.json()["id"]


def test_the_whole_paid_path_lands_in_postgres(
    filmed: tuple[Actor, str, str], pg_container: Container
) -> None:
    """Before asserting anything survives, assert it was written at all.

    Read with raw SQL rather than through the repositories, so a repository that returns its own
    argument would fail here.
    """
    actor, project_id, job_id = filmed
    from .dbsupport import raw

    with raw(admin_dsn()) as conn:
        assert conn.execute(
            "SELECT status FROM project WHERE id = %s", (project_id,)
        ).fetchone()[0] == "generating"
        assert conn.execute(
            "SELECT count(*) FROM consent_record WHERE project_id = %s", (project_id,)
        ).fetchone()[0] == 1
        assert conn.execute(
            "SELECT count(*) FROM gate_approval WHERE project_id = %s AND gate = 'a'",
            (project_id,),
        ).fetchone()[0] == 1
        assert conn.execute(
            "SELECT retry_budget_per_clip FROM gate_approval WHERE project_id = %s AND gate = 'b'",
            (project_id,),
        ).fetchone()[0] == 2
        assert conn.execute(
            "SELECT count(*) FROM job_projection WHERE id = %s", (job_id,)
        ).fetchone()[0] == 1
        assert conn.execute(
            "SELECT jsonb_array_length(clips) FROM storyboard_projection WHERE project_id = %s",
            (project_id,),
        ).fetchone()[0] == CLIP_COUNT
        assert conn.execute(
            "SELECT count(*) FROM credit_reservation WHERE tenant_id = %s AND status = 'open'",
            (actor.tenant_id,),
        ).fetchone()[0] == 1
        # The paid step wrote a `reserve` row, and the subscription wrote a topup.
        kinds = {
            r[0]
            for r in conn.execute(
                "SELECT DISTINCT kind FROM credit_ledger WHERE tenant_id = %s", (actor.tenant_id,)
            ).fetchall()
        }
        assert {"subscription_topup", "reserve"} <= kinds


def test_the_project_and_its_job_survive_a_restart(
    filmed: tuple[Actor, str, str], restarted: Container
) -> None:
    """A brand-new process answers the cold-start question the web app asks on load.

    `GET /projects` carrying `current_job_id` is the whole cold-start path — there is no
    `GET /jobs`, so without it a client has to remember the mapping itself, in `localStorage`, and
    lose the running film on a device switch (AC-M2-16). That only works if the job is in the
    database, which is what this asserts.
    """
    actor, project_id, job_id = filmed
    client = TestClient(create_app(restarted))

    listed = client.get("/api/v1/projects", headers=actor.headers)
    assert listed.status_code == 200, listed.text
    [project] = listed.json()
    assert project["id"] == project_id
    assert project["status"] == ProjectStatus.GENERATING.value
    assert project["current_job_id"] == job_id

    job = client.get(f"/api/v1/jobs/{job_id}", headers=actor.headers)
    assert job.status_code == 200, job.text
    assert job.json()["status"] == JobStatus.GENERATING.value
    assert job.json()["spend"]["ceiling_credits"] == CEILING_AT_2


def test_the_bearer_token_still_works_after_a_restart(
    filmed: tuple[Actor, str, str], restarted: Container
) -> None:
    """The token was issued by the first process's `TokenStore` and is resolved by the second's.

    In-memory, this is the assertion that fails: a `TokenStore` dictionary dies with the process, so
    every user would be logged out by a deploy. It passes here because `api_token` holds the sha256
    of the token and `pfs_principal_for_token` resolves it.
    """
    actor, _project_id, _job_id = filmed
    client = TestClient(create_app(restarted))

    principal = restarted.tokens.principal(actor.token)
    assert (principal.tenant_id, principal.user_id) == (actor.tenant_id, actor.user_id)
    assert client.get("/api/v1/credits", headers=actor.headers).status_code == 200
    assert client.get("/api/v1/projects", headers={"Authorization": "Bearer tok-x"}).status_code == 401


def test_the_ledger_and_both_balances_survive_a_restart(
    filmed: tuple[Actor, str, str], restarted: Container
) -> None:
    """Balances are folds, so surviving a restart means the *rows* survived, not a stored number.

    Studio grants 1200 and the first segment's ceiling is reserved, so settled is untouched and
    available is lower by exactly the reservation — recomputed by a process that never saw the
    original request.
    """
    actor, _project_id, job_id = filmed
    client = TestClient(create_app(restarted))

    body = client.get("/api/v1/credits", headers=actor.headers).json()
    assert body["settled"] == 1200
    assert body["open_reservations"] > 0
    assert body["available"] == 1200 - body["open_reservations"]
    assert body["subscription"] == {
        "plan": "studio",
        "active": True,
        "monthly_allowance": 1200,
        "renews_at": "2026-01-31T00:00:00Z",
    }

    ledger = client.get("/api/v1/credits/ledger", headers=actor.headers).json()
    kinds = [row["kind"] for row in ledger]
    assert "subscription_topup" in kinds
    assert "reserve" in kinds

    # And the reservation is still attributable to the job it was taken for.
    spend = restarted.credits.job_spend(actor.scope, job_id, ceiling_credits=CEILING_AT_2)
    assert spend.credits_reserved == body["open_reservations"]
    assert spend.credits_consumed == 0
    assert spend.ceiling_credits == CEILING_AT_2


def test_a_restart_does_not_remint_ids_over_existing_rows(
    filmed: tuple[Actor, str, str], restarted: Container
) -> None:
    """The bug this catches is silent data loss, not a crash.

    `IdFactory` is sequential and per-process, and `put` is an upsert because it stands in for
    `dict[id] = record`. A fresh process that restarts its counters at 1 therefore mints
    `prj_000001` again and *overwrites* the first project rather than failing. So the second
    container reads the highest id already stored and resumes above it (`IdFactory.resume_after`).
    """
    actor, project_id, _job_id = filmed
    client = TestClient(create_app(restarted))

    created = client.post(
        "/api/v1/projects",
        json={"name": "second film", "target_runtime_s": 90, "rights_attested": True},
        headers=actor.headers,
    )
    assert created.status_code == 201, created.text
    second = created.json()["id"]
    assert second != project_id

    listed = {p["id"]: p["name"] for p in client.get("/api/v1/projects", headers=actor.headers).json()}
    assert listed == {project_id: "Rosh Hashanah 2026", second: "second film"}


def test_gate_history_survives_a_restart_in_the_order_it_happened(
    filmed: tuple[Actor, str, str], restarted: Container
) -> None:
    """A gate may sit for days (`docs/03 §3`), so its history outliving the process is the point of
    storing it. The order matters as much as the rows: Gate A then Gate B, never the reverse."""
    actor, project_id, _job_id = filmed
    history = restarted.gates.history(actor.scope, project_id)
    assert [(a.gate, a.approved) for a in history] == [("a", True), ("b", True)]
    assert history[1].retry_budget_per_clip == 2
    assert restarted.gates.latest(actor.scope, project_id, "b") == history[1]


def test_a_restart_sees_the_storyboard_it_priced(
    filmed: tuple[Actor, str, str], restarted: Container
) -> None:
    """The quote is recomputed from the stored clips rather than stored, so the same film must
    price identically in a new process — otherwise a reload could show a user a different ceiling
    than the one they approved."""
    actor, project_id, _job_id = filmed
    client = TestClient(create_app(restarted))
    body = client.get(f"/api/v1/projects/{project_id}/storyboard", headers=actor.headers).json()
    assert len(body["route"]) == CLIP_COUNT
    assert body["quote"]["ceiling_credits"] == CEILING_AT_2
    assert body["route"][0]["occluder"]["source_object"] == "white visitor coat"
    # The device catalogue travels with the storyboard, banned rows included (`AC-M2-18`).
    assert [d["device_id"] for d in body["devices"] if d["banned"]] == ["confetti_particles"]
