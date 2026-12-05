"""The Postgres connection, the migration runner, and the tenant scope as the server sees it.

Two layers of isolation, both live at once, because they fail differently:

* **The Python predicate.** Every repository method takes a `TenantScope` and puts it in the
  `WHERE` clause. This is the layer that works no matter which role the process connects as.
* **Row-level security.** Every transaction declares its tenant with
  `set_config('pfs.tenant_id', …, true)`, which is the predicate the policies in
  `migrations/0002` and `0004` read. This is the layer that still holds when a query forgets the
  first one.

The second layer only does anything when the connection is a non-superuser, non-BYPASSRLS role —
`pfs_app` after `0004` gives it LOGIN. Connected as the owner, RLS is skipped silently, which is
why `tests/api/test_postgres_rls.py` connects as `pfs_app` and would otherwise prove nothing.

Connections are thread-local. `CreditService`'s lock is what stops an oversell and it is held
across a read-then-insert, so two threads must not share a connection or one thread's `SET LOCAL`
lands inside the other's transaction.
"""

from __future__ import annotations

import hashlib
import os
import re
import threading
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from .identity import TenantScope

try:
    import psycopg
except ModuleNotFoundError as exc:  # pragma: no cover - exercised by the no-driver path
    # `psycopg[binary]` is the `postgres` EXTRA in pyproject.toml, not a dependency of this
    # section. `pfs_api` must import, and its whole fast suite must pass, on a machine that has
    # neither the driver nor a server — so the failure is deferred to the first `Database(...)`,
    # where it can say what is missing, instead of taking down `import pfs_api`.
    psycopg = None  # type: ignore[assignment]
    _DRIVER_ERROR: ModuleNotFoundError | None = exc
else:
    _DRIVER_ERROR = None

#: Where the DSN comes from. Absent means "no database", and every database-backed test skips —
#: the same rule the `fixtures` tier follows for its corpus (`tests/ingest/conftest.py`).
DATABASE_URL_ENV = "PFS_DATABASE_URL"

#: The non-superuser role the application is meant to connect as (`migrations/0002`). RLS is
#: skipped for superusers and BYPASSRLS roles, so a deployment that connects as the owner has the
#: policies installed and not enforced.
APP_ROLE = "pfs_app"

MIGRATIONS_DIR = Path(__file__).parent / "migrations"

#: The runner's own bookkeeping. Database-scoped, which matters: `CREATE ROLE` in `0002` is
#: cluster-scoped, so a second database in the same cluster sees an empty ledger and re-runs a
#: statement that has already taken effect. `0004` makes the role creation idempotent for exactly
#: that reason.
LEDGER_TABLE = "schema_migration"

_ID_PATTERN = re.compile(r"^([a-z]{3,4})_(\d+)$")

#: Every (table, column) that holds an `IdFactory` id, so the counters can be restored after a
#: restart. Without this, a fresh process mints `prj_000001` again and `put` — an upsert, matching
#: the in-memory `dict[id] = record` it stands in for — overwrites a real project.
_ID_COLUMNS: tuple[tuple[str, str], ...] = (
    ("tenant", "id"),
    ("app_user", "id"),
    ("project", "id"),
    ("consent_record", "id"),
    ("gate_approval", "id"),
    ("escalation_resolution", "id"),
    ("credit_ledger", "id"),
    ("credit_ledger", "ref_id"),
    ("credit_reservation", "id"),
    ("job_projection", "id"),
)


def database_url() -> str | None:
    """The configured DSN, or `None` when there is no database."""
    return os.environ.get(DATABASE_URL_ENV) or None


def token_digest(token: str) -> str:
    """`api_token.token_sha256`. Tokens are stored hashed; a leaked dump must not be a keyring."""
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


@dataclass(frozen=True)
class AppliedMigration:
    filename: str
    sha256: str
    already: bool


class Database:
    """A thread-local connection per DSN, and the tenant scope wrapped around every statement."""

    def __init__(self, dsn: str) -> None:
        if psycopg is None:  # pragma: no cover - exercised by the no-driver path
            raise RuntimeError(
                "a Postgres-backed Container needs the psycopg driver, which is the optional "
                '`postgres` extra: uv pip install -e ".[postgres]"'
            ) from _DRIVER_ERROR
        self.dsn = dsn
        self._local = threading.local()
        self._all: list[psycopg.Connection[Any]] = []
        self._lock = threading.Lock()

    # -- connections ------------------------------------------------------- #

    def connection(self) -> psycopg.Connection[Any]:
        existing: psycopg.Connection[Any] | None = getattr(self._local, "conn", None)
        if existing is not None and not existing.closed:
            return existing
        conn = psycopg.connect(self.dsn, autocommit=False)
        self._local.conn = conn
        with self._lock:
            self._all.append(conn)
        return conn

    def close(self) -> None:
        with self._lock:
            connections, self._all = self._all, []
        for conn in connections:
            if not conn.closed:
                conn.close()
        self._local = threading.local()

    @contextmanager
    def scoped(self, scope: TenantScope | None) -> Iterator[psycopg.Cursor[Any]]:
        """One transaction, with `pfs.tenant_id` set for its duration.

        `set_config(..., is_local => true)` rather than `SET LOCAL` because the tenant id is a
        value, and `SET` takes no parameters — building the statement by string interpolation is
        how a scope becomes an injection point.

        `scope=None` is for the two reads that happen *before* a tenant is known: resolving a
        bearer token, and the migration runner. Both go through a `SECURITY DEFINER` function or
        run as the owner; neither can be reached from a route.
        """
        conn = self.connection()
        try:
            with conn.transaction(), conn.cursor() as cur:
                if scope is not None:
                    cur.execute(
                        "SELECT set_config('pfs.tenant_id', %s, true)", (scope.tenant_id,)
                    )
                yield cur
        except BaseException:
            # A failed transaction leaves the connection unusable until it is rolled back;
            # `conn.transaction()` does that, but a broken connection must not be handed on.
            if conn.closed:
                self._local.conn = None
            raise

    # -- schema ------------------------------------------------------------ #

    def apply_migrations(self) -> list[AppliedMigration]:
        """Run every `migrations/*.sql` not yet recorded, in filename order, one per transaction.

        Forward-only and recorded by filename, so a re-run is a no-op rather than the
        `DuplicateObject` that `0002`'s bare `CREATE ROLE` produced the first time this was
        pointed at a second database.
        """
        applied: list[AppliedMigration] = []
        conn = self.connection()
        with conn.transaction(), conn.cursor() as cur:
            cur.execute(
                f"""
                CREATE TABLE IF NOT EXISTS {LEDGER_TABLE} (
                  filename   text PRIMARY KEY,
                  sha256     text NOT NULL,
                  applied_at timestamptz NOT NULL DEFAULT now()
                )
                """
            )
        for path in sorted(MIGRATIONS_DIR.glob("*.sql")):
            sql = path.read_text(encoding="utf-8")
            digest = hashlib.sha256(sql.encode("utf-8")).hexdigest()
            with conn.transaction(), conn.cursor() as cur:
                cur.execute(
                    f"SELECT sha256 FROM {LEDGER_TABLE} WHERE filename = %s", (path.name,)
                )
                row = cur.fetchone()
                if row is not None:
                    if row[0] != digest:
                        raise RuntimeError(
                            f"{path.name} has changed since it was applied "
                            f"({row[0][:12]} -> {digest[:12]}). Migrations are forward-only: add "
                            f"a new file rather than editing an applied one."
                        )
                    applied.append(AppliedMigration(path.name, digest, already=True))
                    continue
                cur.execute(sql)
                cur.execute(
                    f"INSERT INTO {LEDGER_TABLE} (filename, sha256) VALUES (%s, %s)",
                    (path.name, digest),
                )
                applied.append(AppliedMigration(path.name, digest, already=False))
        return applied

    def id_counters(self) -> dict[str, int]:
        """The highest id already minted per prefix, so `IdFactory` resumes instead of colliding."""
        highest: dict[str, int] = {}
        conn = self.connection()
        with conn.transaction(), conn.cursor() as cur:
            for table, column in _ID_COLUMNS:
                cur.execute(
                    "SELECT to_regclass(%s) IS NOT NULL", (f"public.{table}",)
                )
                exists = cur.fetchone()
                if not exists or not exists[0]:
                    continue
                # No tenant scope: this is a schema-wide maximum, and an id counter is not
                # tenant data. It runs as the owner at startup, never from a route.
                cur.execute(f"SELECT DISTINCT {column} FROM {table}")
                for (value,) in cur.fetchall():
                    match = _ID_PATTERN.match(value or "")
                    if match is None:
                        continue
                    prefix, digits = match.group(1), int(match.group(2))
                    if digits > highest.get(prefix, 0):
                        highest[prefix] = digits
        return highest
