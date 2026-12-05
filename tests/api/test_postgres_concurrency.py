"""Concurrent jobs cannot oversell — on Postgres this time (AC-M2-05).

`tests/api/test_concurrency.py` proves this against the in-memory store. The invariant is the most
expensive one in the section to get wrong, so it is re-proved against real tables: the ledger rows
are now round-tripping through `jsonb`, `timestamptz` and a `bigserial` ordering column, and every
thread has its own connection and its own transaction.

**What this does and does not prove.** `CreditService` holds one `threading.RLock` across the
read-then-insert, and that lock is the anti-oversell mechanism (`billing/repository.py`). These
tests show it still works with Postgres underneath. They do **not** show that two API *processes*
against one database cannot oversell — a `threading.RLock` is process-local, so they can. The fix is
the `SELECT … FOR UPDATE` on the tenant's `subscription` row that `migrations/0002`'s closing
comment sketches, taken inside the same critical section; it belongs in `CreditService`, where the
invariant lives, and it is not done. Stated here rather than left to be discovered, because a
green concurrency test is exactly the thing that would let it be assumed.
"""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor

from fastapi.testclient import TestClient

from pfs_api import create_app
from pfs_api.container import Container
from pfs_api.errors import PaymentRequired

from .conftest import CEILING_AT_2, SEGMENT_CEILING_AT_2, Actor, Seeder
from .dbsupport import DATABASE_MARKS, admin_dsn, raw

pytestmark = DATABASE_MARKS

WORKERS = 16


def test_racing_reservations_cannot_oversell_a_postgres_tenant(pg_container: Container) -> None:
    """300 credits on Starter, sixteen threads each wanting 100. Exactly three may win.

    Sixteen threads means sixteen connections and sixteen transactions, so this is also the test
    that says the thread-local connection handling does not let one thread's `set_config` land
    inside another's transaction.
    """
    tenant, user = pg_container.provision(
        tenant_name="Acme", email="owner@acme.test", token="tok-a"
    )
    actor = Actor(tenant_id=tenant.id, user_id=user.id, token="tok-a")
    pg_container.credits.subscribe(actor.scope, "starter")  # 300

    def attempt(index: int) -> bool:
        try:
            pg_container.credits.reserve(
                actor.scope, credits=100, job_id=f"job_{index}", segment_id="seg0"
            )
            return True
        except PaymentRequired:
            return False

    with ThreadPoolExecutor(max_workers=WORKERS) as pool:
        results = list(pool.map(attempt, range(WORKERS)))

    balances = pg_container.credits.balances(actor.scope)
    assert sum(results) == 3
    assert balances.open_reservations == 300
    assert balances.available == 0
    assert balances.settled == 300  # a reservation is not a charge

    # The rows, counted in the database rather than through the service that wrote them.
    with raw(admin_dsn()) as conn:
        assert conn.execute(
            "SELECT count(*) FROM credit_reservation WHERE tenant_id = %s AND status = 'open'",
            (actor.tenant_id,),
        ).fetchone()[0] == 3
        assert conn.execute(
            "SELECT count(*) FROM credit_ledger WHERE tenant_id = %s AND kind = 'reserve'",
            (actor.tenant_id,),
        ).fetchone()[0] == 3


def test_available_never_goes_negative_under_a_reservation_storm_on_postgres(
    pg_container: Container,
) -> None:
    """Mixed sizes over 64 attempts, so the winners are not simply the first three. The floor is
    what matters, and it is read back as a fold over the stored rows."""
    tenant, user = pg_container.provision(
        tenant_name="Acme", email="owner@acme.test", token="tok-a"
    )
    actor = Actor(tenant_id=tenant.id, user_id=user.id, token="tok-a")
    pg_container.credits.subscribe(actor.scope, "studio")  # 1200

    def attempt(index: int) -> None:
        try:
            pg_container.credits.reserve(
                actor.scope,
                credits=[37, 91, 143, 200][index % 4],
                job_id=f"job_{index}",
                segment_id="seg0",
            )
        except PaymentRequired:
            return

    with ThreadPoolExecutor(max_workers=WORKERS) as pool:
        list(pool.map(attempt, range(64)))

    balances = pg_container.credits.balances(actor.scope)
    assert balances.available >= 0
    assert balances.open_reservations <= 1200
    assert balances.settled == 1200


def test_the_ledger_and_the_reservations_never_disagree_after_a_storm(
    pg_container: Container,
) -> None:
    """Two independent folds of the same truth, cross-checked.

    `reserved_total()` derives open reservations from the ledger rows alone; the reservation records
    carry it directly. If the two ever disagree a dispute becomes unresolvable, so this is asserted
    rather than assumed — and on Postgres it is also a check that the `meta` jsonb carrying
    `reservation_id` on a consume survives storage.
    """
    from pfs_api.billing.ledger import reserved_total

    tenant, user = pg_container.provision(
        tenant_name="Acme", email="owner@acme.test", token="tok-a"
    )
    actor = Actor(tenant_id=tenant.id, user_id=user.id, token="tok-a")
    pg_container.credits.subscribe(actor.scope, "studio")

    reservations = []
    for i in range(4):
        try:
            reservations.append(
                pg_container.credits.reserve(
                    actor.scope, credits=200, job_id=f"job_{i}", segment_id="seg0"
                )
            )
        except PaymentRequired:
            break
    assert reservations, "nothing was reserved, so this test proved nothing"

    pg_container.credits.consume(
        actor.scope,
        credits=50,
        generation_id="gen_1",
        reservation_id=reservations[0].id,
        job_id=reservations[0].job_id,
    )

    rows = pg_container.ledger.rows(actor.scope)
    from_rows = reserved_total(rows)
    from_records = sum(
        r.remaining for r in pg_container.reservations.open_for_tenant(actor.scope)
    )
    assert from_rows == from_records
    assert pg_container.credits.balances(actor.scope).open_reservations == from_records


def test_parallel_job_submissions_cannot_oversell_on_postgres(pg_container: Container) -> None:
    """Eight concurrent `POST /jobs` against a balance that affords exactly two films.

    The film ceiling is 108 at a cap of 2 and the first segment reserves 54, so 162 credits buy two
    submissions and the third must see 54 available against a 108 requirement — a 402 carrying the
    shortfall, whatever order the threads interleave in. This is the level that catches a *route*
    which reintroduced the gap by checking entitlement and reserving in two calls.
    """
    seed = Seeder(container=pg_container)
    tenant, user = pg_container.provision(
        tenant_name="Acme", email="owner@acme.test", token="tok-a"
    )
    actor = Actor(tenant_id=tenant.id, user_id=user.id, token="tok-a")

    project = seed.project(actor)
    assets = seed.assets(actor, project.id)
    seed.curation(actor, project.id, assets)
    seed.storyboard(actor, project.id)
    seed.subscribe(actor, "studio", grant=False)
    pg_container.credits.grant(actor.scope, 162, note="exactly one and a half films")

    app = create_app(pg_container)
    with TestClient(app) as client:
        gate_a = client.post(
            f"/api/v1/projects/{project.id}/curation", json={}, headers=actor.headers
        )
        assert gate_a.status_code == 200, gate_a.text
        gate_b = client.post(
            f"/api/v1/projects/{project.id}/storyboard",
            json={"retry_budget_per_clip": 2},
            headers=actor.headers,
        )
        assert gate_b.status_code == 200, gate_b.text

    payload = {"project_id": project.id, "draft": False}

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

    balances = pg_container.credits.balances(actor.scope)
    assert balances.open_reservations == 2 * SEGMENT_CEILING_AT_2
    assert balances.available == 162 - 2 * SEGMENT_CEILING_AT_2
    assert balances.available >= 0

    # Two jobs in the table, not eight, and the ledger agrees.
    with raw(admin_dsn()) as conn:
        assert conn.execute(
            "SELECT count(*) FROM job_projection WHERE tenant_id = %s", (actor.tenant_id,)
        ).fetchone()[0] == 2
        assert conn.execute(
            "SELECT count(*) FROM credit_reservation WHERE tenant_id = %s AND status = 'open'",
            (actor.tenant_id,),
        ).fetchone()[0] == 2
