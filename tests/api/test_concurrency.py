"""Concurrent jobs cannot oversell (AC-M2-05).

Two levels, because they fail differently:

* **Service level** — many threads racing `reserve` on one tenant. Proves the read-then-write is one
  critical section.
* **HTTP level** — many threads racing `POST /jobs`. Proves the *route* did not reintroduce the gap
  by checking entitlement and reserving in two calls.

Routes are declared `def`, so FastAPI runs them in a threadpool and these are genuinely parallel.
Each thread gets its own `TestClient` over the **same** app, so the container, ledger and lock are
shared exactly as they would be under uvicorn.
"""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor

from fastapi.testclient import TestClient

from pfs_api import create_app
from pfs_api.container import Container
from pfs_api.errors import PaymentRequired

from .conftest import CEILING_AT_2, SEGMENT_CEILING_AT_2, Actor, Ready, Seeder

WORKERS = 16


def test_racing_reservations_cannot_oversell_the_tenant(
    container: Container, acme: Actor
) -> None:
    """300 credits, sixteen threads each wanting 100. Exactly three may win."""
    container.credits.subscribe(acme.scope, "starter")

    def attempt(index: int) -> bool:
        try:
            container.credits.reserve(
                acme.scope, credits=100, job_id=f"job_{index}", segment_id="seg0"
            )
            return True
        except PaymentRequired:
            return False

    with ThreadPoolExecutor(max_workers=WORKERS) as pool:
        results = list(pool.map(attempt, range(WORKERS)))

    balances = container.credits.balances(acme.scope)
    assert sum(results) == 3
    assert balances.open_reservations == 300
    assert balances.available == 0


def test_available_never_goes_negative_under_a_reservation_storm(
    container: Container, acme: Actor
) -> None:
    """Mixed sizes, so the winners are not simply the first three. The floor is what matters."""
    container.credits.subscribe(acme.scope, "studio")  # 1200

    def attempt(index: int) -> None:
        try:
            container.credits.reserve(
                acme.scope,
                credits=[37, 91, 143, 200][index % 4],
                job_id=f"job_{index}",
                segment_id="seg0",
            )
        except PaymentRequired:
            return

    with ThreadPoolExecutor(max_workers=WORKERS) as pool:
        list(pool.map(attempt, range(64)))

    balances = container.credits.balances(acme.scope)
    assert balances.available >= 0
    assert balances.open_reservations <= 1200
    assert balances.settled == 1200  # nothing was consumed; reservations never move settled


def test_parallel_job_submissions_cannot_oversell(
    container: Container, seed: Seeder, ready: Ready
) -> None:
    """Eight concurrent `POST /jobs` against a balance that affords exactly two films.

    Film ceiling is 108 at a cap of 2; the first segment reserves 54. With 162 credits the third
    submission must see 54 available against a 108 requirement and get a 402 with the shortfall —
    whatever order the threads interleave in.
    """
    actor = ready.actor
    seed.subscribe(actor, "studio", grant=False)
    container.credits.grant(actor.scope, 162, note="exactly one and a half films")
    _approve_gate_b(container, actor, ready.project_id)

    app = create_app(container)
    payload = {"project_id": ready.project_id, "draft": False}

    def submit(_: int) -> tuple[int, dict[str, object]]:
        with TestClient(app) as client:
            response = client.post("/api/v1/jobs", json=payload, headers=actor.headers)
            return response.status_code, response.json()

    with ThreadPoolExecutor(max_workers=8) as pool:
        results = list(pool.map(submit, range(8)))

    accepted = [body for code, body in results if code == 202]
    refused = [body for code, body in results if code == 402]

    assert len(accepted) == 2, results
    assert len(refused) == 6
    assert all(r["reason"] == "insufficient_credits" for r in refused)
    assert all(r["required_credits"] == CEILING_AT_2 for r in refused)
    assert all(r["shortfall_credits"] == CEILING_AT_2 - r["available_credits"] for r in refused)

    balances = container.credits.balances(actor.scope)
    assert balances.open_reservations == 2 * SEGMENT_CEILING_AT_2
    assert balances.available == 162 - 2 * SEGMENT_CEILING_AT_2
    assert balances.available >= 0


def _approve_gate_b(container: Container, actor: Actor, project_id: str) -> None:
    app = create_app(container)
    with TestClient(app) as client:
        response = client.post(
            f"/api/v1/projects/{project_id}/storyboard",
            json={"retry_budget_per_clip": 2},
            headers=actor.headers,
        )
        assert response.status_code == 200, response.text
