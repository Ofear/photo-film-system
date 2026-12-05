"""Postgres implementations of every port in `repositories.py`, plus the token store.

Twelve repositories and one `TokenStore`, a table each, no dictionaries. The three billing ports
live in `billing/postgres.py`. Each one implements the same contract as its in-memory counterpart,
and `tests/api/test_postgres_repositories.py` runs the *same* assertions against both — because a
fake that is easier than reality is a lie nine sections inherit (`CLAUDE.md`).

Three rules hold throughout:

* **The tenant predicate is in the SQL, always.** `WHERE tenant_id = %s` on every read and every
  write, in addition to the RLS policy the transaction activates. The policy is the layer that
  survives a query that forgets; the predicate is the layer that survives connecting as the owner,
  where RLS is skipped silently.
* **`put` is an upsert**, because it stands in for `dict[id] = record`. The two append-only tables
  (`credit_ledger`, `escalation_resolution`) are the exceptions and say so.
* **Read order is stated, never inherited.** In-memory reads return insertion order for free;
  Postgres returns whatever the plan produces, so every list read here has an explicit `ORDER BY`
  that matches what the in-memory version happened to give. `GateRepo.latest` is the one that
  bites: it means the newest *written* approval, which is neither the largest `at` (the suite's
  clock is fixed) nor the largest `id` (gate ids come from two counters).

`_projection` tables belong to this section and stand in for read models S2/S3/S4/S6/S8 own; see
the header of `migrations/0005`.
"""

from __future__ import annotations

from typing import Any

from psycopg.types.json import Jsonb

from pfs_contracts.domain import PolicyFlag, Tone

from .db import Database, token_digest
from .errors import Unauthorized
from .identity import ApiToken, Principal, Role, Tenant, TenantScope, TokenStore, User
from .jsonio import decode_list, decode_record, encode_list
from .records import (
    AssetRecord,
    ClipPlanRecord,
    ClipStatusRecord,
    ConsentRecord,
    CurationRecord,
    DeviceOptionRecord,
    EscalationDecision,
    EscalationOption,
    EscalationRecord,
    EscalationResolution,
    GateApproval,
    JobRecord,
    JobStatus,
    PausedReason,
    ProjectRecord,
    ProjectStatus,
    RenditionRecord,
    SegmentRecord,
    StoryboardRecord,
    ViolationRecord,
)

#: The statuses `JobRepo.active` counts as live. Kept identical to `InMemoryJobRepo.active` rather
#: than re-derived, because the plan's concurrency limit counts the same set and "a job is running"
#: has to mean one thing in this section (`routers/projects.py::_current_job_id`).
_LIVE_JOB_STATUSES: tuple[str, ...] = (
    JobStatus.CREATED.value,
    JobStatus.PLANNING.value,
    JobStatus.GENERATING.value,
    JobStatus.ASSEMBLING.value,
    JobStatus.DELIVERING.value,
    JobStatus.PAUSED.value,
)


class _Repo:
    def __init__(self, db: Database) -> None:
        self.db = db


# --------------------------------------------------------------------------- #
# Tenants, users, projects, consent — rows this section owns outright
# --------------------------------------------------------------------------- #


class PostgresTenantRepo(_Repo):
    """`tenant` (0001) with the RLS policy 0002 forgot and 0004 added.

    A tenant row can only be written inside a transaction that has already declared that tenant, so
    the scope for `put` comes from the record itself. That is not a workaround: it means no code
    path can create a tenant it is not acting as.
    """

    def put(self, tenant: Tenant) -> Tenant:
        scope = TenantScope(tenant_id=tenant.id)
        with self.db.scoped(scope) as cur:
            cur.execute(
                """
                INSERT INTO tenant (id, name, created_at) VALUES (%s, %s, %s)
                ON CONFLICT (id) DO UPDATE SET name = EXCLUDED.name,
                                               created_at = EXCLUDED.created_at
                """,
                (tenant.id, tenant.name, tenant.created_at),
            )
        return tenant

    def get(self, tenant_id: str) -> Tenant | None:
        with self.db.scoped(TenantScope(tenant_id=tenant_id)) as cur:
            cur.execute("SELECT id, name, created_at FROM tenant WHERE id = %s", (tenant_id,))
            row = cur.fetchone()
        return None if row is None else Tenant(id=row[0], name=row[1], created_at=row[2])


class PostgresUserRepo(_Repo):
    """`app_user` (0001).

    The table carries `UNIQUE (tenant_id, email)`, which the in-memory repo does not. That is the
    table being stricter than the dictionary, not a mismatch to paper over: two users with one
    email inside a tenant is the state that makes "who attested this?" unanswerable, and
    `consent_record.attested_by` points here.
    """

    def put(self, user: User) -> User:
        with self.db.scoped(TenantScope(tenant_id=user.tenant_id)) as cur:
            cur.execute(
                """
                INSERT INTO app_user (id, tenant_id, email, role) VALUES (%s, %s, %s, %s)
                ON CONFLICT (id) DO UPDATE SET email = EXCLUDED.email, role = EXCLUDED.role
                """,
                (user.id, user.tenant_id, user.email, user.role.value),
            )
        return user

    def get(self, scope: TenantScope, user_id: str) -> User | None:
        with self.db.scoped(scope) as cur:
            cur.execute(
                "SELECT id, tenant_id, email, role FROM app_user WHERE tenant_id = %s AND id = %s",
                (scope.tenant_id, user_id),
            )
            row = cur.fetchone()
        if row is None:
            return None
        return User(id=row[0], tenant_id=row[1], email=row[2], role=Role(row[3]))


class PostgresProjectRepo(_Repo):
    """`project` (0001) plus the `asset_count` column 0005 added."""

    _COLUMNS = (
        "id, tenant_id, name, policy_pack_id, target_runtime_s, status, created_at, created_by, "
        "asset_count"
    )

    def put(self, project: ProjectRecord) -> ProjectRecord:
        with self.db.scoped(TenantScope(tenant_id=project.tenant_id)) as cur:
            cur.execute(
                """
                INSERT INTO project (id, tenant_id, name, policy_pack_id, target_runtime_s,
                                     status, created_by, created_at, asset_count)
                VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)
                ON CONFLICT (id) DO UPDATE SET
                    name = EXCLUDED.name,
                    policy_pack_id = EXCLUDED.policy_pack_id,
                    target_runtime_s = EXCLUDED.target_runtime_s,
                    status = EXCLUDED.status,
                    asset_count = EXCLUDED.asset_count
                """,
                (
                    project.id,
                    project.tenant_id,
                    project.name,
                    project.policy_pack_id,
                    project.target_runtime_s,
                    project.status.value,
                    project.created_by,
                    project.created_at,
                    project.asset_count,
                ),
            )
        return project

    def get(self, scope: TenantScope, project_id: str) -> ProjectRecord | None:
        with self.db.scoped(scope) as cur:
            cur.execute(
                f"SELECT {self._COLUMNS} FROM project WHERE tenant_id = %s AND id = %s",
                (scope.tenant_id, project_id),
            )
            row = cur.fetchone()
        return None if row is None else self._record(row)

    def list(self, scope: TenantScope) -> list[ProjectRecord]:
        with self.db.scoped(scope) as cur:
            cur.execute(
                f"SELECT {self._COLUMNS} FROM project WHERE tenant_id = %s ORDER BY id",
                (scope.tenant_id,),
            )
            rows = cur.fetchall()
        return [self._record(r) for r in rows]

    @staticmethod
    def _record(row: tuple[Any, ...]) -> ProjectRecord:
        return ProjectRecord(
            id=row[0],
            tenant_id=row[1],
            name=row[2],
            policy_pack_id=row[3],
            target_runtime_s=row[4],
            status=ProjectStatus(row[5]),
            created_at=row[6],
            created_by=row[7],
            asset_count=row[8],
        )


class PostgresConsentRepo(_Repo):
    """`consent_record` (0001). Append-only in spirit and in the grant: 0002 gives this table
    SELECT and INSERT only, no UPDATE — an attestation is not edited."""

    def put(self, record: ConsentRecord) -> ConsentRecord:
        with self.db.scoped(TenantScope(tenant_id=record.tenant_id)) as cur:
            cur.execute(
                """
                INSERT INTO consent_record
                    (id, tenant_id, project_id, attested_by, attested_at, rights_attested)
                VALUES (%s, %s, %s, %s, %s, %s)
                ON CONFLICT (id) DO NOTHING
                """,
                (
                    record.id,
                    record.tenant_id,
                    record.project_id,
                    record.attested_by,
                    record.attested_at,
                    record.rights_attested,
                ),
            )
        return record

    def for_project(self, scope: TenantScope, project_id: str) -> list[ConsentRecord]:
        with self.db.scoped(scope) as cur:
            cur.execute(
                """
                SELECT id, tenant_id, project_id, attested_by, attested_at, rights_attested
                FROM consent_record WHERE tenant_id = %s AND project_id = %s ORDER BY seq
                """,
                (scope.tenant_id, project_id),
            )
            rows = cur.fetchall()
        return [
            ConsentRecord(
                id=r[0],
                tenant_id=r[1],
                project_id=r[2],
                attested_by=r[3],
                attested_at=r[4],
                rights_attested=r[5],
            )
            for r in rows
        ]


class PostgresGateRepo(_Repo):
    """`gate_approval` (0001), ordered by the `seq` column 0005 added.

    `latest` is the most recently WRITTEN approval for a gate. Ordering by `at` is wrong under the
    fixed clock the suite uses (two approvals share a microsecond) and ordering by `id` is wrong
    always (`gtb_000001` sorts before `gta_000002`), so insertion order needed a column of its own.
    """

    _COLUMNS = (
        "id, tenant_id, project_id, gate, approved, actor, at, include_asset_ids, "
        "exclude_asset_ids, overrides, retry_budget_per_clip, accept_ceiling_credits, reason"
    )

    def put(self, approval: GateApproval) -> GateApproval:
        with self.db.scoped(TenantScope(tenant_id=approval.tenant_id)) as cur:
            cur.execute(
                """
                INSERT INTO gate_approval
                    (id, tenant_id, project_id, gate, approved, actor, at, include_asset_ids,
                     exclude_asset_ids, overrides, retry_budget_per_clip, accept_ceiling_credits,
                     reason)
                VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
                ON CONFLICT (id) DO NOTHING
                """,
                (
                    approval.id,
                    approval.tenant_id,
                    approval.project_id,
                    approval.gate,
                    approval.approved,
                    approval.actor,
                    approval.at,
                    list(approval.include_asset_ids),
                    list(approval.exclude_asset_ids),
                    Jsonb(approval.overrides),
                    approval.retry_budget_per_clip,
                    approval.accept_ceiling_credits,
                    approval.reason,
                ),
            )
        return approval

    def latest(self, scope: TenantScope, project_id: str, gate: str) -> GateApproval | None:
        with self.db.scoped(scope) as cur:
            cur.execute(
                f"""
                SELECT {self._COLUMNS} FROM gate_approval
                WHERE tenant_id = %s AND project_id = %s AND gate = %s
                ORDER BY seq DESC LIMIT 1
                """,
                (scope.tenant_id, project_id, gate),
            )
            row = cur.fetchone()
        return None if row is None else self._record(row)

    def history(self, scope: TenantScope, project_id: str) -> list[GateApproval]:
        with self.db.scoped(scope) as cur:
            cur.execute(
                f"""
                SELECT {self._COLUMNS} FROM gate_approval
                WHERE tenant_id = %s AND project_id = %s ORDER BY seq
                """,
                (scope.tenant_id, project_id),
            )
            rows = cur.fetchall()
        return [self._record(r) for r in rows]

    @staticmethod
    def _record(row: tuple[Any, ...]) -> GateApproval:
        return GateApproval(
            id=row[0],
            tenant_id=row[1],
            project_id=row[2],
            gate=row[3],
            approved=row[4],
            actor=row[5],
            at=row[6],
            include_asset_ids=list(row[7] or []),
            exclude_asset_ids=list(row[8] or []),
            overrides=dict(row[9] or {}),
            retry_budget_per_clip=row[10],
            accept_ceiling_credits=row[11],
            reason=row[12],
        )


class PostgresEscalationResolutionRepo(_Repo):
    """`escalation_resolution` (0003). The one table here that is genuinely append-only.

    0003 puts `UNIQUE (tenant_id, job_id, clip_id)` and `DO INSTEAD NOTHING` rules on it, so a
    second decision on the same clip raises rather than replacing the first — where the in-memory
    version overwrites. The table is right and the dictionary is wrong: two justifications for one
    clip with no way to tell which one shipped it is precisely what 0003's comment refuses. The
    route already returns 409 before reaching here (`routers/jobs.py`), so the raise is a backstop.
    """

    _COLUMNS = (
        "id, tenant_id, job_id, clip_id, decision, actor, at, justification, ledger_row_id"
    )

    def put(self, record: EscalationResolution) -> EscalationResolution:
        with self.db.scoped(TenantScope(tenant_id=record.tenant_id)) as cur:
            cur.execute(
                """
                INSERT INTO escalation_resolution
                    (id, tenant_id, job_id, clip_id, decision, actor, at, justification,
                     ledger_row_id)
                VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)
                """,
                (
                    record.id,
                    record.tenant_id,
                    record.job_id,
                    record.clip_id,
                    record.decision.value,
                    record.actor,
                    record.at,
                    record.justification,
                    record.ledger_row_id,
                ),
            )
        return record

    def for_job(self, scope: TenantScope, job_id: str) -> list[EscalationResolution]:
        with self.db.scoped(scope) as cur:
            cur.execute(
                f"""
                SELECT {self._COLUMNS} FROM escalation_resolution
                WHERE tenant_id = %s AND job_id = %s ORDER BY clip_id
                """,
                (scope.tenant_id, job_id),
            )
            rows = cur.fetchall()
        return [self._record(r) for r in rows]

    def for_clip(
        self, scope: TenantScope, job_id: str, clip_id: str
    ) -> EscalationResolution | None:
        with self.db.scoped(scope) as cur:
            cur.execute(
                f"""
                SELECT {self._COLUMNS} FROM escalation_resolution
                WHERE tenant_id = %s AND job_id = %s AND clip_id = %s
                """,
                (scope.tenant_id, job_id, clip_id),
            )
            row = cur.fetchone()
        return None if row is None else self._record(row)

    @staticmethod
    def _record(row: tuple[Any, ...]) -> EscalationResolution:
        return EscalationResolution(
            id=row[0],
            tenant_id=row[1],
            job_id=row[2],
            clip_id=row[3],
            decision=EscalationDecision(row[4]),
            actor=row[5],
            at=row[6],
            justification=row[7],
            ledger_row_id=row[8],
        )


class PostgresTokenStore(TokenStore):
    """`api_token` + `app_user` (0001), and the answer to the defect that made 0002 unusable.

    The scope comes from the token, so this is the one lookup that necessarily happens *before*
    any tenant is known — and 0002's policies on `api_token` and `app_user` make it return nothing
    in that state. Measured as `pfs_app` with `pfs.tenant_id` unset:
    `SELECT count(*) FROM api_token` -> 0. Authentication was unreachable.

    So the read goes through `pfs_principal_for_token` (0004): one `SECURITY DEFINER` function that
    takes a digest the caller must already hold and returns only that token's principal. It cannot
    enumerate and it cannot be pointed anywhere else. Everything after it is scoped normally.

    Tokens are stored as `sha256`, never in the clear — the column in 0001 is named
    `token_sha256` and this is the code that makes the name true. A leaked dump is then not a
    keyring, and the price is that a token cannot be shown to the user twice.
    """

    def __init__(self, db: Database) -> None:
        super().__init__()
        self.db = db
        self._users_repo = PostgresUserRepo(db)

    def add_user(self, user: User) -> User:
        return self._users_repo.put(user)

    def issue(self, token: str, user: User) -> ApiToken:
        self.add_user(user)
        with self.db.scoped(TenantScope(tenant_id=user.tenant_id)) as cur:
            cur.execute(
                """
                INSERT INTO api_token (token_sha256, user_id, tenant_id, revoked)
                VALUES (%s, %s, %s, false)
                ON CONFLICT (token_sha256) DO UPDATE SET
                    user_id = EXCLUDED.user_id, revoked = false
                """,
                (token_digest(token), user.id, user.tenant_id),
            )
        return ApiToken(token=token, user_id=user.id, tenant_id=user.tenant_id)

    def revoke(self, token: str) -> None:
        """Scoped by the digest alone, and only ever flips the flag to true.

        Revocation cannot require the tenant scope: it is called when a token is believed
        compromised, which is exactly when nobody wants to resolve it first. It is an UPDATE the
        caller could not SELECT, so it goes through the same narrow route as the lookup.
        """
        with self.db.scoped(None) as cur:
            cur.execute(
                "UPDATE api_token SET revoked = true WHERE token_sha256 = %s",
                (token_digest(token),),
            )

    def user(self, user_id: str) -> User | None:
        """No scope available, so this reads the row the SECURITY DEFINER path already trusts.

        `TokenStore.user` is a lookup by id with no tenant argument in its signature — a shape
        that only works because the caller already authenticated. Kept as-is rather than widened,
        because changing it is a contract change and nothing in this section calls it on a path
        where the scope is unknown.
        """
        with self.db.scoped(None) as cur:
            cur.execute(
                "SELECT id, tenant_id, email, role FROM app_user WHERE id = %s", (user_id,)
            )
            row = cur.fetchone()
        if row is None:
            return None
        return User(id=row[0], tenant_id=row[1], email=row[2], role=Role(row[3]))

    def principal(self, token: str | None) -> Principal:
        if not token:
            raise Unauthorized("missing bearer token")
        with self.db.scoped(None) as cur:
            cur.execute(
                "SELECT user_id, tenant_id, role FROM pfs_principal_for_token(%s)",
                (token_digest(token),),
            )
            row = cur.fetchone()
        if row is None:
            raise Unauthorized("unknown or revoked bearer token")
        return Principal(tenant_id=row[1], user_id=row[0], role=Role(row[2]))


# --------------------------------------------------------------------------- #
# Read models produced elsewhere — `*_projection` tables (0005)
# --------------------------------------------------------------------------- #


class PostgresAssetRepo(_Repo):
    """`asset_projection` (0005).

    `get` returns a deleted asset; `for_project` does not. That asymmetry is in the in-memory repo
    too and it is load-bearing: `DELETE /assets/{id}` is also the per-person opt-out, and the route
    needs to tell "never existed" (404) from "already removed" (also 404, but after checking the
    flag) rather than have the repo decide for it.
    """

    _COLUMNS = (
        "id, tenant_id, project_id, thumbnail_key, people_count, faces_visible, setting, tone, "
        "quality_score, policy_flags, deleted, deleted_reason"
    )

    def put(self, asset: AssetRecord) -> AssetRecord:
        with self.db.scoped(TenantScope(tenant_id=asset.tenant_id)) as cur:
            cur.execute(
                """
                INSERT INTO asset_projection
                    (id, tenant_id, project_id, thumbnail_key, people_count, faces_visible,
                     setting, tone, quality_score, policy_flags, deleted, deleted_reason)
                VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
                ON CONFLICT (id) DO UPDATE SET
                    project_id = EXCLUDED.project_id,
                    thumbnail_key = EXCLUDED.thumbnail_key,
                    people_count = EXCLUDED.people_count,
                    faces_visible = EXCLUDED.faces_visible,
                    setting = EXCLUDED.setting,
                    tone = EXCLUDED.tone,
                    quality_score = EXCLUDED.quality_score,
                    policy_flags = EXCLUDED.policy_flags,
                    deleted = EXCLUDED.deleted,
                    deleted_reason = EXCLUDED.deleted_reason
                """,
                (
                    asset.id,
                    asset.tenant_id,
                    asset.project_id,
                    asset.thumbnail_key,
                    asset.people_count,
                    asset.faces_visible,
                    asset.setting,
                    None if asset.tone is None else asset.tone.value,
                    asset.quality_score,
                    Jsonb(encode_list(asset.policy_flags)),
                    asset.deleted,
                    asset.deleted_reason,
                ),
            )
        return asset

    def get(self, scope: TenantScope, asset_id: str) -> AssetRecord | None:
        with self.db.scoped(scope) as cur:
            cur.execute(
                f"SELECT {self._COLUMNS} FROM asset_projection WHERE tenant_id = %s AND id = %s",
                (scope.tenant_id, asset_id),
            )
            row = cur.fetchone()
        return None if row is None else self._record(row)

    def for_project(self, scope: TenantScope, project_id: str) -> list[AssetRecord]:
        with self.db.scoped(scope) as cur:
            cur.execute(
                f"""
                SELECT {self._COLUMNS} FROM asset_projection
                WHERE tenant_id = %s AND project_id = %s AND NOT deleted ORDER BY id
                """,
                (scope.tenant_id, project_id),
            )
            rows = cur.fetchall()
        return [self._record(r) for r in rows]

    @staticmethod
    def _record(row: tuple[Any, ...]) -> AssetRecord:
        return AssetRecord(
            id=row[0],
            tenant_id=row[1],
            project_id=row[2],
            thumbnail_key=row[3],
            people_count=row[4],
            faces_visible=row[5],
            setting=row[6],
            tone=None if row[7] is None else Tone(row[7]),
            quality_score=row[8],
            policy_flags=[PolicyFlag.model_validate(f) for f in (row[9] or [])],
            deleted=row[10],
            deleted_reason=row[11],
        )


class PostgresCurationRepo(_Repo):
    """`curation_projection` (0005). Keyed by (tenant, project), which is how every caller reads
    it — Gate A has one selection per project, not a history of them."""

    def put(self, record: CurationRecord) -> CurationRecord:
        with self.db.scoped(TenantScope(tenant_id=record.tenant_id)) as cur:
            cur.execute(
                """
                INSERT INTO curation_projection
                    (tenant_id, project_id, selected_asset_ids, excluded_asset_ids)
                VALUES (%s, %s, %s, %s)
                ON CONFLICT (tenant_id, project_id) DO UPDATE SET
                    selected_asset_ids = EXCLUDED.selected_asset_ids,
                    excluded_asset_ids = EXCLUDED.excluded_asset_ids
                """,
                (
                    record.tenant_id,
                    record.project_id,
                    list(record.selected_asset_ids),
                    list(record.excluded_asset_ids),
                ),
            )
        return record

    def get(self, scope: TenantScope, project_id: str) -> CurationRecord | None:
        with self.db.scoped(scope) as cur:
            cur.execute(
                """
                SELECT project_id, tenant_id, selected_asset_ids, excluded_asset_ids
                FROM curation_projection WHERE tenant_id = %s AND project_id = %s
                """,
                (scope.tenant_id, project_id),
            )
            row = cur.fetchone()
        if row is None:
            return None
        return CurationRecord(
            project_id=row[0],
            tenant_id=row[1],
            selected_asset_ids=list(row[2] or []),
            excluded_asset_ids=list(row[3] or []),
        )


class PostgresStoryboardRepo(_Repo):
    """`storyboard_projection` (0005).

    `clips`, `segments`, `validation` and `devices` are `jsonb` because the API never queries
    inside them — it fetches a storyboard whole, prices it, and renders it. Splitting them into
    `clip` and `segment` rows would invent a schema docs/03 §1 assigns to S4, and a second copy of
    S4's measured device library is a copy that can disagree with the first.
    """

    def put(self, record: StoryboardRecord) -> StoryboardRecord:
        with self.db.scoped(TenantScope(tenant_id=record.tenant_id)) as cur:
            cur.execute(
                """
                INSERT INTO storyboard_projection
                    (tenant_id, project_id, clips, segments, validation, retry_factor, devices)
                VALUES (%s, %s, %s, %s, %s, %s, %s)
                ON CONFLICT (tenant_id, project_id) DO UPDATE SET
                    clips = EXCLUDED.clips,
                    segments = EXCLUDED.segments,
                    validation = EXCLUDED.validation,
                    retry_factor = EXCLUDED.retry_factor,
                    devices = EXCLUDED.devices
                """,
                (
                    record.tenant_id,
                    record.project_id,
                    Jsonb(encode_list(record.clips)),
                    Jsonb(encode_list(record.segments)),
                    Jsonb(encode_list(record.validation)),
                    record.retry_factor,
                    Jsonb(encode_list(record.devices)),
                ),
            )
        return record

    def get(self, scope: TenantScope, project_id: str) -> StoryboardRecord | None:
        with self.db.scoped(scope) as cur:
            cur.execute(
                """
                SELECT project_id, tenant_id, clips, segments, validation, retry_factor, devices
                FROM storyboard_projection WHERE tenant_id = %s AND project_id = %s
                """,
                (scope.tenant_id, project_id),
            )
            row = cur.fetchone()
        if row is None:
            return None
        return StoryboardRecord(
            project_id=row[0],
            tenant_id=row[1],
            clips=decode_list(ClipPlanRecord, row[2]),
            segments=decode_list(SegmentRecord, row[3]),
            validation=decode_list(ViolationRecord, row[4]),
            retry_factor=row[5],
            devices=decode_list(DeviceOptionRecord, row[6]),
        )


class PostgresJobRepo(_Repo):
    """`job_projection` (0005).

    `status` and `created_at` are columns because `active` filters on the first and the "which job
    is this project running?" read breaks ties on the second. `clips` is `jsonb` because the API
    only ever folds the whole list (`JobRecord.count`).
    """

    _COLUMNS = (
        "id, tenant_id, project_id, status, created_at, draft, retry_budget_per_clip, "
        "ceiling_credits, paused_reason, clips"
    )

    def put(self, job: JobRecord) -> JobRecord:
        with self.db.scoped(TenantScope(tenant_id=job.tenant_id)) as cur:
            cur.execute(
                """
                INSERT INTO job_projection
                    (id, tenant_id, project_id, status, created_at, draft, retry_budget_per_clip,
                     ceiling_credits, paused_reason, clips)
                VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
                ON CONFLICT (id) DO UPDATE SET
                    project_id = EXCLUDED.project_id,
                    status = EXCLUDED.status,
                    draft = EXCLUDED.draft,
                    retry_budget_per_clip = EXCLUDED.retry_budget_per_clip,
                    ceiling_credits = EXCLUDED.ceiling_credits,
                    paused_reason = EXCLUDED.paused_reason,
                    clips = EXCLUDED.clips
                """,
                (
                    job.id,
                    job.tenant_id,
                    job.project_id,
                    job.status.value,
                    job.created_at,
                    job.draft,
                    job.retry_budget_per_clip,
                    job.ceiling_credits,
                    None if job.paused_reason is None else job.paused_reason.value,
                    Jsonb(encode_list(job.clips)),
                ),
            )
        return job

    def get(self, scope: TenantScope, job_id: str) -> JobRecord | None:
        with self.db.scoped(scope) as cur:
            cur.execute(
                f"SELECT {self._COLUMNS} FROM job_projection WHERE tenant_id = %s AND id = %s",
                (scope.tenant_id, job_id),
            )
            row = cur.fetchone()
        return None if row is None else self._record(row)

    def for_project(self, scope: TenantScope, project_id: str) -> list[JobRecord]:
        with self.db.scoped(scope) as cur:
            cur.execute(
                f"""
                SELECT {self._COLUMNS} FROM job_projection
                WHERE tenant_id = %s AND project_id = %s ORDER BY created_at, id
                """,
                (scope.tenant_id, project_id),
            )
            rows = cur.fetchall()
        return [self._record(r) for r in rows]

    def active(self, scope: TenantScope) -> list[JobRecord]:
        with self.db.scoped(scope) as cur:
            cur.execute(
                f"""
                SELECT {self._COLUMNS} FROM job_projection
                WHERE tenant_id = %s AND status = ANY(%s) ORDER BY created_at, id
                """,
                (scope.tenant_id, list(_LIVE_JOB_STATUSES)),
            )
            rows = cur.fetchall()
        return [self._record(r) for r in rows]

    @staticmethod
    def _record(row: tuple[Any, ...]) -> JobRecord:
        return JobRecord(
            id=row[0],
            tenant_id=row[1],
            project_id=row[2],
            status=JobStatus(row[3]),
            created_at=row[4],
            draft=row[5],
            retry_budget_per_clip=row[6],
            ceiling_credits=row[7],
            paused_reason=None if row[8] is None else PausedReason(row[8]),
            clips=decode_list(ClipStatusRecord, row[9]),
        )


class PostgresEscalationRepo(_Repo):
    """`escalation_projection` (0005).

    One row per (job, clip), replaced rather than appended: a re-escalation of the same clip
    describes the same outstanding decision with a newer contact sheet. The human's *answer* is the
    append-only side, and that is `escalation_resolution`.

    Read order is `clip_id`, not insertion order. The in-memory version returns insertion order,
    which for this port is an accident of the list it uses — the screen shows escalations per clip
    and a stable order is what a reload needs.
    """

    def put(self, record: EscalationRecord) -> EscalationRecord:
        with self.db.scoped(TenantScope(tenant_id=record.tenant_id)) as cur:
            cur.execute(
                """
                INSERT INTO escalation_projection
                    (tenant_id, job_id, clip_id, explanation, contact_sheet_key, options)
                VALUES (%s, %s, %s, %s, %s, %s)
                ON CONFLICT (tenant_id, job_id, clip_id) DO UPDATE SET
                    explanation = EXCLUDED.explanation,
                    contact_sheet_key = EXCLUDED.contact_sheet_key,
                    options = EXCLUDED.options
                """,
                (
                    record.tenant_id,
                    record.job_id,
                    record.clip_id,
                    record.explanation,
                    record.contact_sheet_key,
                    Jsonb(encode_list(record.options)),
                ),
            )
        return record

    def for_job(self, scope: TenantScope, job_id: str) -> list[EscalationRecord]:
        with self.db.scoped(scope) as cur:
            cur.execute(
                """
                SELECT clip_id, tenant_id, job_id, explanation, contact_sheet_key, options
                FROM escalation_projection
                WHERE tenant_id = %s AND job_id = %s ORDER BY clip_id
                """,
                (scope.tenant_id, job_id),
            )
            rows = cur.fetchall()
        return [
            EscalationRecord(
                clip_id=r[0],
                tenant_id=r[1],
                job_id=r[2],
                explanation=r[3],
                contact_sheet_key=r[4],
                options=[decode_record(EscalationOption, o) for o in (r[5] or [])],
            )
            for r in rows
        ]


class PostgresRenditionRepo(_Repo):
    """`rendition_projection` (0005).

    Keyed by (job, kind, resolution) because that triple is what an encode ladder produces exactly
    one of. Re-running assembly must replace a rendition, not leave two rows pointing at different
    storage keys — the state where a delivery link and a thumbnail disagree about which cut shipped.
    """

    def put(self, record: RenditionRecord) -> RenditionRecord:
        with self.db.scoped(TenantScope(tenant_id=record.tenant_id)) as cur:
            cur.execute(
                """
                INSERT INTO rendition_projection
                    (tenant_id, job_id, kind, resolution, bitrate_kbps, codec, storage_key)
                VALUES (%s, %s, %s, %s, %s, %s, %s)
                ON CONFLICT (tenant_id, job_id, kind, resolution) DO UPDATE SET
                    bitrate_kbps = EXCLUDED.bitrate_kbps,
                    codec = EXCLUDED.codec,
                    storage_key = EXCLUDED.storage_key
                """,
                (
                    record.tenant_id,
                    record.job_id,
                    record.kind,
                    record.resolution,
                    record.bitrate_kbps,
                    record.codec,
                    record.storage_key,
                ),
            )
        return record

    def for_job(self, scope: TenantScope, job_id: str) -> list[RenditionRecord]:
        with self.db.scoped(scope) as cur:
            cur.execute(
                """
                SELECT tenant_id, job_id, resolution, bitrate_kbps, codec, storage_key, kind
                FROM rendition_projection WHERE tenant_id = %s AND job_id = %s ORDER BY seq
                """,
                (scope.tenant_id, job_id),
            )
            rows = cur.fetchall()
        return [
            RenditionRecord(
                tenant_id=r[0],
                job_id=r[1],
                resolution=r[2],
                bitrate_kbps=r[3],
                codec=r[4],
                storage_key=r[5],
                kind=r[6],
            )
            for r in rows
        ]


__all__ = [
    "PostgresAssetRepo",
    "PostgresConsentRepo",
    "PostgresCurationRepo",
    "PostgresEscalationRepo",
    "PostgresEscalationResolutionRepo",
    "PostgresGateRepo",
    "PostgresJobRepo",
    "PostgresProjectRepo",
    "PostgresRenditionRepo",
    "PostgresStoryboardRepo",
    "PostgresTenantRepo",
    "PostgresTokenStore",
    "PostgresUserRepo",
]
