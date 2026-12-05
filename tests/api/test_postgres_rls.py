"""Row-level security, proved against the live server.

A leak between tenants is the worst bug this product could ship, so this file is written to be
hard to fool. Three things make it more than a green tick:

1. **It checks its own instrument first.** `test_the_app_role_could_not_bypass_rls_even_if_it_tried`
   asserts the connection is a non-superuser, non-BYPASSRLS, non-owner role. Connected as the owner
   every query below would succeed *and prove nothing*, because PostgreSQL skips RLS silently for
   superusers and BYPASSRLS roles. That is the exact failure mode `migrations/0002`'s own header
   warns about — and `0002` then created the only non-superuser role `NOLOGIN`, so before `0004`
   this test could not have been written at all.
2. **It has a control.** `test_the_owner_sees_both_tenants` runs the same queries as the owner and
   expects to see *both* tenants' rows. If the seeding silently failed, or the truncation between
   tests emptied the database, the isolation assertions would pass vacuously — this is what
   catches that.
3. **It enumerates rather than lists.** `test_every_table_holding_tenant_data_has_rls_enabled_and_forced`
   reads `pg_class` and derives the table list from the schema, so a table added in a future
   migration without a policy fails here instead of leaking in production.

Two of the tests are regressions for defects found by running the migrations for the first time:
the balance views ignored every policy (`0004` DEFECT 1) and an unscoped transaction could read
every tenant's balance.
"""

from __future__ import annotations

import psycopg
import pytest
from fastapi.testclient import TestClient

from pfs_api import create_app
from pfs_api.clock import FixedClock
from pfs_api.container import Container, postgres_container
from pfs_api.db import token_digest
from pfs_api.errors import Unauthorized
from pfs_api.identity import TenantScope
from pfs_api.records import (
    ConsentRecord,
    EscalationDecision,
    EscalationResolution,
    GateApproval,
)

from .conftest import Actor, Seeder
from .dbsupport import APP_ROLE, DATABASE_MARKS, admin_dsn, app_dsn, raw

pytestmark = DATABASE_MARKS

#: Every table that holds tenant-scoped rows, with the column that scopes it. `tenant` is scoped by
#: its own primary key; everything else carries `tenant_id`.
TENANT_COLUMN: dict[str, str] = {
    "tenant": "id",
    "app_user": "tenant_id",
    "api_token": "tenant_id",
    "project": "tenant_id",
    "consent_record": "tenant_id",
    "gate_approval": "tenant_id",
    "subscription": "tenant_id",
    "credit_ledger": "tenant_id",
    "credit_reservation": "tenant_id",
    "escalation_resolution": "tenant_id",
    "asset_projection": "tenant_id",
    "curation_projection": "tenant_id",
    "storyboard_projection": "tenant_id",
    "job_projection": "tenant_id",
    "escalation_projection": "tenant_id",
    "rendition_projection": "tenant_id",
}

#: Tables the migrations create that are deliberately NOT tenant-scoped. Kept explicit so
#: `test_every_table_holding_tenant_data_has_rls_enabled_and_forced` can assert that the schema
#: contains nothing else — a new table is either in `TENANT_COLUMN` or here, never neither.
NOT_TENANT_SCOPED = {"schema_migration"}


def _populate(container: Container, actor: Actor, seed: Seeder) -> dict[str, str]:
    """One row in every tenant-scoped table, for one tenant. Returns the ids worth asserting on."""
    project = seed.project(actor)
    assets = seed.assets(actor, project.id, count=3)
    seed.curation(actor, project.id, assets)
    seed.storyboard(actor, project.id, clips=2)
    seed.subscribe(actor, "studio")

    job = seed.job(actor, project.id)
    seed.escalation(actor, job.id)
    seed.rendition(actor, job.id)

    now = container.clock.now()
    container.consents.put(
        ConsentRecord(
            id=container.ids.next("con"),
            tenant_id=actor.tenant_id,
            project_id=project.id,
            attested_by=actor.user_id,
            attested_at=now,
        )
    )
    container.gates.put(
        GateApproval(
            id=container.ids.next("gta"),
            tenant_id=actor.tenant_id,
            project_id=project.id,
            gate="a",
            approved=True,
            actor=actor.user_id,
            at=now,
        )
    )
    reservation = container.credits.authorize_and_reserve(
        actor.scope,
        required_credits=50,
        reserve_credits=50,
        job_id=job.id,
        segment_id="seg_0",
    )
    resolution_id = container.ids.next("esr")
    row = container.credits.record_escalation_resolution(
        actor.scope,
        resolution_id=resolution_id,
        job_id=job.id,
        clip_id="clip02",
        decision="accept_as_is",
        actor=actor.user_id,
        justification="every alternative device breaks a harder rule",
    )
    container.escalation_resolutions.put(
        EscalationResolution(
            id=resolution_id,
            tenant_id=actor.tenant_id,
            job_id=job.id,
            clip_id="clip02",
            decision=EscalationDecision.ACCEPT_AS_IS,
            actor=actor.user_id,
            at=now,
            justification="every alternative device breaks a harder rule",
            ledger_row_id=row.id,
        )
    )
    return {
        "project_id": project.id,
        "job_id": job.id,
        "asset_id": assets[0].id,
        "reservation_id": reservation.id,
        "ledger_row_id": row.id,
    }


@pytest.fixture
def two_tenants(pg_container: Container) -> tuple[Actor, dict[str, str], Actor, dict[str, str]]:
    """Two fully-populated tenants in one database, seeded as the owner.

    Seeded through the repositories rather than by raw SQL, so what is stored is exactly what the
    application stores — including the foreign keys, which is what makes the seeding a check in its
    own right.
    """
    seed = Seeder(container=pg_container)
    a_tenant, a_user = pg_container.provision(
        tenant_name="Acme", email="owner@acme.test", token="tok-a"
    )
    acme = Actor(tenant_id=a_tenant.id, user_id=a_user.id, token="tok-a")
    b_tenant, b_user = pg_container.provision(
        tenant_name="Rival", email="owner@rival.test", token="tok-b"
    )
    rival = Actor(tenant_id=b_tenant.id, user_id=b_user.id, token="tok-b")
    return acme, _populate(pg_container, acme, seed), rival, _populate(pg_container, rival, seed)


# --------------------------------------------------------------------------- #
# The instrument, checked before it is used
# --------------------------------------------------------------------------- #


def test_the_app_role_could_not_bypass_rls_even_if_it_tried(pg_container: Container) -> None:
    """Without this assertion every other test in this file is worthless.

    PostgreSQL skips row-level security for superusers, for BYPASSRLS roles, and — unless the table
    is `FORCE`d — for the table's owner. A suite that connects as the owner sees every row, passes
    every isolation test by accident, and reports a policy set that enforces nothing.
    """
    with raw(app_dsn()) as conn:
        who, super_, bypass = conn.execute(
            """
            SELECT current_user, rolsuper, rolbypassrls
            FROM pg_roles WHERE rolname = current_user
            """
        ).fetchone()
        owner_of_project = conn.execute(
            "SELECT pg_get_userbyid(relowner) FROM pg_class WHERE relname = 'project'"
        ).fetchone()[0]

    assert who == APP_ROLE
    assert super_ is False, "the app role is a superuser; RLS would be skipped for every query"
    assert bypass is False, "the app role has BYPASSRLS; RLS would be skipped for every query"
    assert owner_of_project != who, "the app role owns the tables; RLS would need FORCE to apply"


def test_every_table_holding_tenant_data_has_rls_enabled_and_forced(
    pg_container: Container,
) -> None:
    """Derived from the schema, not from a list, so a future table cannot be added without a policy.

    `FORCE` matters as much as `ENABLE`: without it a migration or a `psql` session as the owner
    reads every tenant's ledger, which is the state `0002` set for `tenant` and `0004` repaired.
    """
    with raw(admin_dsn()) as conn:
        rows = conn.execute(
            """
            SELECT c.relname, c.relrowsecurity, c.relforcerowsecurity,
                   (SELECT count(*) FROM pg_policy p WHERE p.polrelid = c.oid)
            FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace
            WHERE n.nspname = 'public' AND c.relkind = 'r'
            """
        ).fetchall()

    by_name = {r[0]: r[1:] for r in rows}
    assert set(by_name) == set(TENANT_COLUMN) | NOT_TENANT_SCOPED, (
        "a table exists that is neither declared tenant-scoped nor declared exempt; classify it "
        "before it ships"
    )
    for table in TENANT_COLUMN:
        enabled, forced, policies = by_name[table]
        assert enabled, f"{table} has no row-level security"
        assert forced, f"{table} does not FORCE row-level security, so its owner reads every tenant"
        assert policies >= 1, f"{table} has RLS enabled and no policy, which denies everything"


def test_the_owner_sees_both_tenants(
    two_tenants: tuple[Actor, dict[str, str], Actor, dict[str, str]],
) -> None:
    """The control for every isolation assertion below.

    The owner is superuser here, so it bypasses RLS and must see both tenants in every table. If
    this test fails, the seeding or the per-test truncation is broken and the isolation tests are
    passing on an empty database rather than on an enforced policy.
    """
    acme, _, rival, _ = two_tenants
    with raw(admin_dsn()) as conn:
        for table, column in TENANT_COLUMN.items():
            found = {
                r[0]
                for r in conn.execute(
                    f"SELECT DISTINCT {column} FROM {table}"  # table/column names come from a literal dict
                ).fetchall()
            }
            assert found == {acme.tenant_id, rival.tenant_id}, f"{table} was not seeded for both"


# --------------------------------------------------------------------------- #
# The isolation itself
# --------------------------------------------------------------------------- #


def test_a_scoped_tenant_reads_only_its_own_rows_in_every_table(
    two_tenants: tuple[Actor, dict[str, str], Actor, dict[str, str]],
) -> None:
    """Sixteen tables, one assertion each, as `pfs_app` scoped to Acme.

    Both directions are checked: Acme's rows are present *and* Rival's are absent. Checking only
    the second would pass against a query that returns nothing at all.
    """
    acme, _, rival, _ = two_tenants
    with raw(app_dsn()) as conn:
        conn.execute("SELECT set_config('pfs.tenant_id', %s, false)", (acme.tenant_id,))
        for table, column in TENANT_COLUMN.items():
            visible = {
                r[0]
                for r in conn.execute(
                    f"SELECT DISTINCT {column} FROM {table}"  # table/column names come from a literal dict
                ).fetchall()
            }
            assert visible == {acme.tenant_id}, (
                f"{table} leaked across tenants: scoped to {acme.tenant_id} and saw {visible}"
            )
            assert rival.tenant_id not in visible


def test_the_scope_is_what_decides_and_it_can_be_switched(
    two_tenants: tuple[Actor, dict[str, str], Actor, dict[str, str]],
) -> None:
    """The same connection, two scopes, two disjoint answers.

    This is what says the filtering follows `pfs.tenant_id` rather than something incidental like
    connection order or a cached plan.
    """
    acme, acme_ids, rival, rival_ids = two_tenants
    with raw(app_dsn()) as conn:
        conn.execute("SELECT set_config('pfs.tenant_id', %s, false)", (acme.tenant_id,))
        assert [
            r[0] for r in conn.execute("SELECT id FROM project").fetchall()
        ] == [acme_ids["project_id"]]

        conn.execute("SELECT set_config('pfs.tenant_id', %s, false)", (rival.tenant_id,))
        assert [
            r[0] for r in conn.execute("SELECT id FROM project").fetchall()
        ] == [rival_ids["project_id"]]


def test_an_unscoped_transaction_sees_nothing_at_all(
    two_tenants: tuple[Actor, dict[str, str], Actor, dict[str, str]],
) -> None:
    """Fail closed. `pfs_current_tenant()` is NULL and `tenant_id = NULL` is never true.

    This is the behaviour that makes the auth path need `pfs_principal_for_token` (`0004` DEFECT 5):
    a forgotten scope reads nothing rather than reading everything, which is the right direction to
    fail in, and it is also why the token lookup could not go through a policy.
    """
    with raw(app_dsn()) as conn:
        assert conn.execute("SELECT pfs_current_tenant()").fetchone()[0] is None
        for table in TENANT_COLUMN:
            count = conn.execute(f"SELECT count(*) FROM {table}").fetchone()[0]
            assert count == 0, f"{table} returned {count} rows with no tenant scope set"


def test_a_scope_does_not_outlive_its_transaction(
    two_tenants: tuple[Actor, dict[str, str], Actor, dict[str, str]],
) -> None:
    """A connection is reused; the tenant it was scoped to must not be.

    `Database.scoped` sets `pfs.tenant_id` with `set_config(..., is_local => true)`, which resets at
    commit. With `is_local => false` it would persist for the life of the *connection*, and since
    connections are thread-local and reused, the next request on that thread would run under the
    previous request's tenant — a leak that no single-tenant test would ever show, and that gets
    worse the busier the server is.

    So both halves are asserted: the scope is visible inside its transaction, gone in the next one,
    and a second scope replaces rather than accumulates.
    """
    from pfs_api.db import Database

    acme, acme_ids, rival, rival_ids = two_tenants
    db = Database(app_dsn())
    try:
        with db.scoped(TenantScope(tenant_id=acme.tenant_id)) as cur:
            cur.execute("SELECT pfs_current_tenant()")
            assert cur.fetchone()[0] == acme.tenant_id
            cur.execute("SELECT id FROM project")
            assert [r[0] for r in cur.fetchall()] == [acme_ids["project_id"]]

        with db.scoped(None) as cur:
            cur.execute("SELECT pfs_current_tenant()")
            assert cur.fetchone()[0] is None, "the scope survived its transaction"
            cur.execute("SELECT count(*) FROM project")
            assert cur.fetchone()[0] == 0

        # Same connection, the other tenant. Replacement, not accumulation.
        with db.scoped(TenantScope(tenant_id=rival.tenant_id)) as cur:
            cur.execute("SELECT id FROM project")
            assert [r[0] for r in cur.fetchall()] == [rival_ids["project_id"]]
    finally:
        db.close()


def test_the_balance_views_do_not_leak(
    two_tenants: tuple[Actor, dict[str, str], Actor, dict[str, str]],
) -> None:
    """Regression for the worst defect in the original migration set.

    Before `0004`, measured on this server: scoped to Acme, `SELECT * FROM settled_balance_v`
    returned a row for *every* tenant, and so did the same query with no scope set at all. The
    cause is that a view defaults to `security_invoker = false`, so its body runs as the view's
    owner — superuser here — and the policies on `credit_ledger` and `credit_reservation` are never
    consulted. `0002` then granted SELECT on both views to the application role.

    Money is the most sensitive thing in this schema, and the two objects that summarised it were
    the two the policies did not cover.
    """
    acme, _, rival, _ = two_tenants
    with raw(app_dsn()) as conn:
        conn.execute("SELECT set_config('pfs.tenant_id', %s, false)", (acme.tenant_id,))
        settled = conn.execute("SELECT tenant_id, settled FROM settled_balance_v").fetchall()
        available = conn.execute(
            "SELECT tenant_id, settled, open_reservations, available FROM available_balance_v"
        ).fetchall()

    assert [r[0] for r in settled] == [acme.tenant_id]
    assert [r[0] for r in available] == [acme.tenant_id]
    assert rival.tenant_id not in {r[0] for r in settled + available}
    # Studio grants 1200 and the seeding reserves 50, so the fold is visible as well as scoped.
    assert settled[0][1] == 1200
    assert available[0] == (acme.tenant_id, 1200, 50, 1150)


def test_the_balance_views_are_empty_without_a_scope(
    two_tenants: tuple[Actor, dict[str, str], Actor, dict[str, str]],
) -> None:
    """The same defect from the other direction: before `0004` this returned every tenant's
    balance to a connection that had not said who it was."""
    with raw(app_dsn()) as conn:
        assert conn.execute("SELECT count(*) FROM settled_balance_v").fetchone()[0] == 0
        assert conn.execute("SELECT count(*) FROM available_balance_v").fetchone()[0] == 0


def test_writing_another_tenants_row_is_refused(
    two_tenants: tuple[Actor, dict[str, str], Actor, dict[str, str]],
) -> None:
    """`WITH CHECK`, not just `USING`. A read-only policy stops exfiltration and permits
    *implanting* — writing a project into someone else's tenant, which is worse."""
    acme, _, rival, rival_ids = two_tenants
    with raw(app_dsn()) as conn:
        conn.execute("SELECT set_config('pfs.tenant_id', %s, false)", (acme.tenant_id,))
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            conn.execute(
                """
                INSERT INTO project (id, tenant_id, name, status, created_by)
                VALUES ('prj_smuggled', %s, 'implanted', 'created', %s)
                """,
                (rival.tenant_id, rival.user_id),
            )
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            conn.execute(
                "INSERT INTO credit_ledger (id, tenant_id, ts, delta_credits, kind, ref_type, "
                "ref_id, balance_after) VALUES ('led_smuggled', %s, now(), 999, 'grant', "
                "'grant', 'g', 999)",
                (rival.tenant_id,),
            )

    with raw(admin_dsn()) as conn:
        assert conn.execute(
            "SELECT count(*) FROM project WHERE id = 'prj_smuggled'"
        ).fetchone()[0] == 0
        assert conn.execute(
            "SELECT count(*) FROM credit_ledger WHERE id = 'led_smuggled'"
        ).fetchone()[0] == 0
        # And Rival's own rows are untouched.
        assert conn.execute(
            "SELECT count(*) FROM project WHERE tenant_id = %s", (rival.tenant_id,)
        ).fetchone()[0] == 1
        assert rival_ids["project_id"] is not None


def test_updating_another_tenants_row_changes_nothing(
    two_tenants: tuple[Actor, dict[str, str], Actor, dict[str, str]],
) -> None:
    """An UPDATE whose target the policy hides reports zero rows rather than raising.

    That silence is the dangerous shape: code that does not check the row count reads it as
    success. The assertion is therefore on the other tenant's data, not on the statement.
    """
    acme, _, _rival, rival_ids = two_tenants
    with raw(app_dsn()) as conn:
        conn.execute("SELECT set_config('pfs.tenant_id', %s, false)", (acme.tenant_id,))
        result = conn.execute(
            "UPDATE project SET name = 'vandalised' WHERE id = %s", (rival_ids["project_id"],)
        )
        assert result.rowcount == 0

    with raw(admin_dsn()) as conn:
        name = conn.execute(
            "SELECT name FROM project WHERE id = %s", (rival_ids["project_id"],)
        ).fetchone()[0]
    assert name == "Rosh Hashanah 2026"


def test_the_token_lookup_returns_only_that_tokens_principal(
    two_tenants: tuple[Actor, dict[str, str], Actor, dict[str, str]],
) -> None:
    """`pfs_principal_for_token` is the one pre-scope read in the system, so its narrowness is the
    thing to pin: one row for a token you hold, nothing for a token you do not."""
    acme, _, rival, _ = two_tenants
    with raw(app_dsn()) as conn:
        for actor, token in ((acme, "tok-a"), (rival, "tok-b")):
            rows = conn.execute(
                "SELECT user_id, tenant_id, role FROM pfs_principal_for_token(%s)",
                (token_digest(token),),
            ).fetchall()
            assert rows == [(actor.user_id, actor.tenant_id, "owner")]

        assert (
            conn.execute(
                "SELECT count(*) FROM pfs_principal_for_token(%s)", (token_digest("tok-nope"),)
            ).fetchone()[0]
            == 0
        )
        # It takes a digest, so the plaintext token is not a key to it either.
        assert (
            conn.execute(
                "SELECT count(*) FROM pfs_principal_for_token(%s)", ("tok-a",)
            ).fetchone()[0]
            == 0
        )


def test_a_revoked_token_stops_resolving(
    two_tenants: tuple[Actor, dict[str, str], Actor, dict[str, str]],
    pg_container: Container,
) -> None:
    """Revocation is why these are opaque stored tokens rather than JWTs: a leaked long-lived
    credential that cannot be withdrawn is the failure mode that actually hurts."""
    assert pg_container.tokens.principal("tok-a") is not None
    pg_container.tokens.revoke("tok-a")
    with pytest.raises(Unauthorized):
        pg_container.tokens.principal("tok-a")
    # The other tenant's token is unaffected — revocation is per token, not per tenant.
    assert pg_container.tokens.principal("tok-b") is not None


# --------------------------------------------------------------------------- #
# The same isolation, through the application rather than through SQL
# --------------------------------------------------------------------------- #


@pytest.fixture
def app_role_container(
    two_tenants: tuple[Actor, dict[str, str], Actor, dict[str, str]], clock: FixedClock
) -> Container:
    """A second container on the same database, connected as `pfs_app`.

    The rows were seeded as the owner; every read below happens under the policies. Migrations are
    off — this connection is not privileged enough to run them, which is itself the right shape for
    an application role.
    """
    built = postgres_container(app_dsn(), clock=clock, apply_migrations=False)
    yield built  # type: ignore[misc]
    if built.db is not None:
        built.db.close()


def test_the_repositories_return_nothing_for_another_tenant_under_rls(
    two_tenants: tuple[Actor, dict[str, str], Actor, dict[str, str]],
    app_role_container: Container,
) -> None:
    """The repository layer with both defences live: the `WHERE` clause and the policy.

    Asked for Rival's rows *using Rival's own ids* but with Acme's scope, every port returns
    empty — which is what a compromised or buggy route would try.
    """
    acme, acme_ids, _rival, rival_ids = two_tenants
    c = app_role_container
    scope = TenantScope(tenant_id=acme.tenant_id)

    assert c.projects.get(scope, rival_ids["project_id"]) is None
    assert c.jobs.get(scope, rival_ids["job_id"]) is None
    assert c.assets.get(scope, rival_ids["asset_id"]) is None
    assert c.reservations.get(scope, rival_ids["reservation_id"]) is None
    assert c.storyboards.get(scope, rival_ids["project_id"]) is None
    assert c.curation.get(scope, rival_ids["project_id"]) is None
    assert c.escalations.for_job(scope, rival_ids["job_id"]) == []
    assert c.renditions.for_job(scope, rival_ids["job_id"]) == []
    assert c.escalation_resolutions.for_job(scope, rival_ids["job_id"]) == []
    assert [p.id for p in c.projects.list(scope)] == [acme_ids["project_id"]]

    # And its own rows are readable, so the emptiness above is the policy and not a broken DSN.
    assert c.projects.get(scope, acme_ids["project_id"]) is not None
    assert c.jobs.get(scope, acme_ids["job_id"]) is not None


def test_one_tenants_credits_are_not_another_tenants_credits_under_rls(
    two_tenants: tuple[Actor, dict[str, str], Actor, dict[str, str]],
    app_role_container: Container,
) -> None:
    """Balances are folds over the ledger, so an isolation failure in the ledger shows up as the
    wrong number here — the version of this bug a user would actually see on their bill."""
    acme, _, rival, _ = two_tenants
    c = app_role_container
    for actor in (acme, rival):
        balances = c.credits.balances(TenantScope(tenant_id=actor.tenant_id))
        assert (balances.settled, balances.open_reservations, balances.available) == (
            1200,
            50,
            1150,
        ), f"{actor.tenant_id} sees a balance folded from more than its own rows"

    rows = c.ledger.rows(TenantScope(tenant_id=acme.tenant_id))
    assert rows, "no ledger rows at all, so this test proved nothing"
    assert {r.tenant_id for r in rows} == {acme.tenant_id}


def test_the_http_api_refuses_another_tenants_project_under_rls(
    two_tenants: tuple[Actor, dict[str, str], Actor, dict[str, str]],
    app_role_container: Container,
) -> None:
    """End to end, over HTTP, on the real policies: Rival's bearer token cannot reach Acme's
    project, and the answer is a 404 rather than a 403 — an existence check is a leak too."""
    _acme, acme_ids, _rival, _ = two_tenants
    client = TestClient(create_app(app_role_container))

    mine = client.get("/api/v1/projects", headers={"Authorization": "Bearer tok-a"})
    assert mine.status_code == 200, mine.text
    assert [p["id"] for p in mine.json()] == [acme_ids["project_id"]]

    theirs = client.get("/api/v1/projects", headers={"Authorization": "Bearer tok-b"})
    assert theirs.status_code == 200, theirs.text
    assert acme_ids["project_id"] not in [p["id"] for p in theirs.json()]

    trespass = client.get(
        f"/api/v1/projects/{acme_ids['project_id']}/curation",
        headers={"Authorization": "Bearer tok-b"},
    )
    assert trespass.status_code == 404, trespass.text


def test_an_unauthenticated_request_is_refused_under_rls(
    two_tenants: tuple[Actor, dict[str, str], Actor, dict[str, str]],
    app_role_container: Container,
) -> None:
    client = TestClient(create_app(app_role_container))
    assert client.get("/api/v1/projects").status_code == 401
    assert (
        client.get(
            "/api/v1/projects", headers={"Authorization": "Bearer not-a-real-token"}
        ).status_code
        == 401
    )
