"""Plan limits and the gate audit trail.

Concurrency is a subscription-tier gate (`docs/06 §5.1`). It is refused as a 422, not a 402: the
account is entitled, the plan is not, and offering a top-up would be the wrong remedy. It also has a
credit consequence — every running job holds a reservation, so unbounded fan-out would sequester a
tenant's whole balance behind work nobody is waiting on.
"""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from pfs_api.container import Container
from pfs_api.records import JobStatus

from .conftest import Actor, Ready, Seeder


@pytest.fixture
def approved_starter(client: TestClient, container: Container, seed: Seeder, ready: Ready) -> Ready:
    """Starter allows exactly one concurrent job, with credits for several."""
    seed.subscribe(ready.actor, "starter", grant=False)
    container.credits.grant(ready.actor.scope, 5_000, note="plenty")
    response = client.post(
        f"/api/v1/projects/{ready.project_id}/storyboard",
        json={"retry_budget_per_clip": 2},
        headers=ready.actor.headers,
    )
    assert response.status_code == 200
    return ready


def test_a_second_concurrent_job_is_refused_on_the_starter_plan(
    client: TestClient, approved_starter: Ready
) -> None:
    payload = {"project_id": approved_starter.project_id}
    first = client.post("/api/v1/jobs", json=payload, headers=approved_starter.actor.headers)
    assert first.status_code == 202

    second = client.post("/api/v1/jobs", json=payload, headers=approved_starter.actor.headers)

    assert second.status_code == 422
    violation = second.json()["violations"][0]
    assert violation["rule_id"] == "plan.concurrency"
    assert "Starter plan allows 1 concurrent job" in violation["message"]


def test_cancelling_frees_the_concurrency_slot(
    client: TestClient, container: Container, approved_starter: Ready
) -> None:
    payload = {"project_id": approved_starter.project_id}
    headers = approved_starter.actor.headers
    job_id = client.post("/api/v1/jobs", json=payload, headers=headers).json()["id"]

    client.request("DELETE", f"/api/v1/jobs/{job_id}", headers=headers)
    second = client.post("/api/v1/jobs", json=payload, headers=headers)

    assert second.status_code == 202
    assert container.credits.balances(approved_starter.actor.scope).open_reservations > 0


def test_a_completed_job_does_not_hold_a_slot(
    client: TestClient, container: Container, approved_starter: Ready
) -> None:
    payload = {"project_id": approved_starter.project_id}
    headers = approved_starter.actor.headers
    job_id = client.post("/api/v1/jobs", json=payload, headers=headers).json()["id"]

    job = container.jobs.get(approved_starter.actor.scope, job_id)
    job.status = JobStatus.COMPLETE
    container.jobs.put(job)

    assert client.post("/api/v1/jobs", json=payload, headers=headers).status_code == 202


def test_a_paused_job_still_holds_a_slot(
    client: TestClient, container: Container, approved_starter: Ready
) -> None:
    """A job paused on balance is resumable and still owns its reservation, so it still counts."""
    payload = {"project_id": approved_starter.project_id}
    headers = approved_starter.actor.headers
    job_id = client.post("/api/v1/jobs", json=payload, headers=headers).json()["id"]

    job = container.jobs.get(approved_starter.actor.scope, job_id)
    job.status = JobStatus.PAUSED
    container.jobs.put(job)

    assert client.post("/api/v1/jobs", json=payload, headers=headers).status_code == 422


def test_the_studio_plan_allows_three(
    client: TestClient, container: Container, seed: Seeder, ready: Ready
) -> None:
    seed.subscribe(ready.actor, "studio", grant=False)
    container.credits.grant(ready.actor.scope, 5_000)
    client.post(
        f"/api/v1/projects/{ready.project_id}/storyboard",
        json={"retry_budget_per_clip": 2},
        headers=ready.actor.headers,
    )
    payload = {"project_id": ready.project_id}

    codes = [
        client.post("/api/v1/jobs", json=payload, headers=ready.actor.headers).status_code
        for _ in range(4)
    ]

    assert codes == [202, 202, 202, 422]


def test_another_tenants_jobs_do_not_consume_the_slot(
    client: TestClient, container: Container, seed: Seeder, approved_starter: Ready, rival: Actor
) -> None:
    """Concurrency is per tenant. If it were not, one noisy tenant would throttle everyone."""
    rival_project = seed.project(rival)
    rival_assets = seed.assets(rival, rival_project.id)
    seed.curation(rival, rival_project.id, rival_assets)
    seed.storyboard(rival, rival_project.id)
    seed.subscribe(rival, "starter", grant=False)
    container.credits.grant(rival.scope, 5_000)
    client.post(f"/api/v1/projects/{rival_project.id}/curation", json={}, headers=rival.headers)
    client.post(
        f"/api/v1/projects/{rival_project.id}/storyboard",
        json={"retry_budget_per_clip": 2},
        headers=rival.headers,
    )

    assert client.post(
        "/api/v1/jobs",
        json={"project_id": approved_starter.project_id},
        headers=approved_starter.actor.headers,
    ).status_code == 202
    assert client.post(
        "/api/v1/jobs", json={"project_id": rival_project.id}, headers=rival.headers
    ).status_code == 202


def test_the_gate_history_keeps_every_decision_in_order(
    client: TestClient, container: Container, seed: Seeder, ready: Ready
) -> None:
    """Rejections are part of the record. "Who approved this, and what did they see?" is answered
    from this list, and a rejection followed by an approval is exactly the interesting case."""
    seed.subscribe(ready.actor, "studio")
    path = f"/api/v1/projects/{ready.project_id}/storyboard"
    client.post(path, json={"reject": True, "reason": "clip 3 repeats"}, headers=ready.actor.headers)
    client.post(path, json={"retry_budget_per_clip": 2}, headers=ready.actor.headers)

    history = container.gates.history(ready.actor.scope, ready.project_id)

    assert [(a.gate, a.approved) for a in history] == [("a", True), ("b", False), ("b", True)]
    assert history[1].reason == "clip 3 repeats"
    assert all(a.actor == ready.actor.user_id for a in history)


def test_jobs_for_project_is_tenant_scoped(
    container: Container, seed: Seeder, acme: Actor, rival: Actor
) -> None:
    project = seed.project(acme)
    seed.job(acme, project.id)
    assert len(container.jobs.for_project(acme.scope, project.id)) == 1
    assert container.jobs.for_project(rival.scope, project.id) == []
