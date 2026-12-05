"""Everything the database tier needs to skip cleanly, and to prove what it claims.

Two rules shape this file.

**It must skip, never fail, when there is no server.** `PFS_DATABASE_URL` unset, the `psycopg`
driver not installed, or the server not answering — all three are a skip with the reason named, the
same contract the `fixtures` tier keeps for its corpus (`tests/ingest/conftest.py`). A suite that
goes red on a machine with no database is a broken suite.

**It must never touch the configured database.** `PFS_DATABASE_URL` names a *cluster* here; every
test runs in a throwaway database created beside it and dropped at the end. The tests truncate
tables between cases, and truncating someone's ledger is not a thing a test suite gets to do.

The password below is a test credential for a database that exists for the length of a test run.
`migrations/0004` deliberately does not set one — a password in a migration is a committed secret —
so the harness sets its own.
"""

from __future__ import annotations

import os
from collections.abc import Iterator
from contextlib import contextmanager
from typing import Any

import pytest

#: The cluster to work in. Absent means "no database", and every test below skips.
ADMIN_URL_ENV = "PFS_DATABASE_URL"

#: The throwaway database. Dropped and recreated at the start of every session, so a run always
#: starts from the migrations rather than from whatever the last run left.
#:
#: Named with the process id because it is DROPPED and recreated: a fixed name means two concurrent
#: runs in the same cluster destroy each other's schema mid-test, which is not a hypothetical —
#: another agent working in this repo, or a stray script, produced exactly that (four setup errors
#: in tests that pass in isolation). A per-process name makes the collision impossible.
TEST_DATABASE = f"pfs_api_test_{os.getpid()}"

#: The non-superuser role `migrations/0002` creates and `0004` gives LOGIN. Connecting as this
#: role is what makes the RLS tests mean anything: as the owner, RLS is skipped silently.
APP_ROLE = "pfs_app"
APP_PASSWORD = "pfs-test-app-only"


def _driver_available() -> tuple[bool, str]:
    try:
        import psycopg  # noqa: F401
    except ModuleNotFoundError:
        return False, (
            "psycopg is not installed; it is the optional `postgres` extra "
            '(uv pip install -e ".[postgres]")'
        )
    return True, ""


def _server_reachable(dsn: str) -> tuple[bool, str]:
    import psycopg

    try:
        with psycopg.connect(dsn, autocommit=True, connect_timeout=5) as conn:
            conn.execute("SELECT 1")
    except Exception as exc:  # any failure to reach the server is a skip, not an error
        return False, f"{ADMIN_URL_ENV} is set but the server did not answer: {exc}"
    return True, ""


def _probe() -> tuple[str | None, str]:
    """`(admin_dsn, skip_reason)`. Exactly one of the two is meaningful."""
    admin = os.environ.get(ADMIN_URL_ENV) or None
    if admin is None:
        return None, f"${ADMIN_URL_ENV} is not set, so there is no database to test against"
    ok, why = _driver_available()
    if not ok:
        return None, why
    ok, why = _server_reachable(admin)
    if not ok:
        return None, why
    return admin, ""


ADMIN_DSN, SKIP_REASON = _probe()
database_available = ADMIN_DSN is not None

#: Tags a test into the database tier, so `pytest -m "not database"` excludes it even on a machine
#: that has a server.
database_tier = pytest.mark.database

#: Skips when there is no server. Separate from the tier for the same reason `tests/ingest` keeps
#: them separate: a test can be slow-and-self-contained, or fast-and-needing-the-resource.
skip_without_database = pytest.mark.skipif(not database_available, reason=SKIP_REASON)

#: Both, for a module-level `pytestmark`. Must be a list — passing one `MarkDecorator` into another
#: makes it an argument rather than composing them, which silently drops the skip.
DATABASE_MARKS = [database_tier, skip_without_database]


def _with_dbname(dsn: str, dbname: str) -> str:
    from psycopg.conninfo import conninfo_to_dict, make_conninfo

    params = conninfo_to_dict(dsn)
    params["dbname"] = dbname
    return make_conninfo(**params)


def _with_user(dsn: str, user: str, password: str) -> str:
    from psycopg.conninfo import conninfo_to_dict, make_conninfo

    params = conninfo_to_dict(dsn)
    params["user"] = user
    params["password"] = password
    return make_conninfo(**params)


def admin_dsn() -> str:
    """The owner's connection to the throwaway database. RLS is skipped for this role."""
    assert ADMIN_DSN is not None, SKIP_REASON
    return _with_dbname(ADMIN_DSN, TEST_DATABASE)


def app_dsn() -> str:
    """The same database as `pfs_app`: non-superuser, non-owner, no BYPASSRLS.

    The only connection under which the policies in `0002`/`0004`/`0005` do anything.
    """
    return _with_user(admin_dsn(), APP_ROLE, APP_PASSWORD)


@contextmanager
def raw(dsn: str) -> Iterator[Any]:
    """A plain autocommit connection, for the assertions that must not go through a repository."""
    import psycopg

    with psycopg.connect(dsn, autocommit=True) as conn:
        yield conn


def create_test_database() -> None:
    """Drop and recreate `TEST_DATABASE`, then run every migration into it.

    Recreated rather than truncated so a run always exercises the migrations from nothing — which
    is how `0002`'s cluster-scoped `CREATE ROLE` was caught: the second database in the cluster
    failed with `DuplicateObject`, and the first one never would have.
    """
    from pfs_api.db import Database

    assert ADMIN_DSN is not None, SKIP_REASON
    with raw(ADMIN_DSN) as conn:
        conn.execute(
            "SELECT pg_terminate_backend(pid) FROM pg_stat_activity WHERE datname = %s",
            (TEST_DATABASE,),
        )
        conn.execute(f'DROP DATABASE IF EXISTS "{TEST_DATABASE}"')
        conn.execute(f'CREATE DATABASE "{TEST_DATABASE}"')

    db = Database(admin_dsn())
    try:
        db.apply_migrations()
    finally:
        db.close()

    # `0004` gives pfs_app LOGIN and deliberately leaves the credential to the operator. The role
    # is cluster-scoped, so this is the one thing the harness changes outside its own database.
    #
    # `ALTER ROLE ... PASSWORD` takes no bind parameter (`syntax error at or near "$1"`), so the
    # literal is composed by psycopg's own quoting rather than by an f-string.
    from psycopg import sql

    with raw(admin_dsn()) as conn:
        conn.execute(
            sql.SQL("ALTER ROLE {} PASSWORD {}").format(
                sql.Identifier(APP_ROLE), sql.Literal(APP_PASSWORD)
            )
        )


def drop_test_database() -> None:
    assert ADMIN_DSN is not None, SKIP_REASON
    with raw(ADMIN_DSN) as conn:
        conn.execute(
            "SELECT pg_terminate_backend(pid) FROM pg_stat_activity WHERE datname = %s",
            (TEST_DATABASE,),
        )
        conn.execute(f'DROP DATABASE IF EXISTS "{TEST_DATABASE}"')


def truncate_everything() -> None:
    """Empty every table between tests, keeping the schema.

    `TRUNCATE`, not `DELETE`: `credit_ledger` and `escalation_resolution` carry
    `DO INSTEAD NOTHING` rules on DELETE (`0001`, `0003`), so a `DELETE` there succeeds, reports
    zero rows and removes nothing — a cleanup that silently does not clean, and the next test
    inherits another test's ledger. `TRUNCATE` is DDL and rules do not apply to it.
    """
    with raw(admin_dsn()) as conn:
        rows = conn.execute(
            "SELECT tablename FROM pg_tables WHERE schemaname = 'public' AND tablename <> %s",
            ("schema_migration",),
        ).fetchall()
        names = ", ".join(f'"{r[0]}"' for r in rows)
        if names:
            conn.execute(f"TRUNCATE {names} RESTART IDENTITY CASCADE")
