"""Persistence ports for everything outside `billing/`.

Every method takes a `TenantScope` first. That is not a convention — it is how row-level security
is expressed in a build with no Postgres (`identity.py`), and it means a route physically cannot
ask for a row without saying whose row it is.

The ports the API *reads* (curation, storyboard, jobs, escalations, renditions) are written by
other sections. In this build they are seeded by tests; in Wave 3 they are backed by the owning
section's tables. The API's projection code does not change either way.
"""

from __future__ import annotations

from typing import Protocol, runtime_checkable

from .identity import Tenant, TenantScope, User
from .records import (
    AssetRecord,
    ConsentRecord,
    CurationRecord,
    EscalationRecord,
    EscalationResolution,
    GateApproval,
    JobRecord,
    LaunchRequest,
    ProjectRecord,
    RenditionRecord,
    StoryboardEdit,
    StoryboardRecord,
)


@runtime_checkable
class TenantRepo(Protocol):
    def put(self, tenant: Tenant) -> Tenant: ...
    def get(self, tenant_id: str) -> Tenant | None: ...


@runtime_checkable
class UserRepo(Protocol):
    def put(self, user: User) -> User: ...
    def get(self, scope: TenantScope, user_id: str) -> User | None: ...


@runtime_checkable
class ProjectRepo(Protocol):
    def put(self, project: ProjectRecord) -> ProjectRecord: ...
    def get(self, scope: TenantScope, project_id: str) -> ProjectRecord | None: ...
    def list(self, scope: TenantScope) -> list[ProjectRecord]: ...


@runtime_checkable
class ConsentRepo(Protocol):
    def put(self, record: ConsentRecord) -> ConsentRecord: ...
    def for_project(self, scope: TenantScope, project_id: str) -> list[ConsentRecord]: ...


@runtime_checkable
class AssetRepo(Protocol):
    def put(self, asset: AssetRecord) -> AssetRecord: ...
    def get(self, scope: TenantScope, asset_id: str) -> AssetRecord | None: ...
    def for_project(self, scope: TenantScope, project_id: str) -> list[AssetRecord]: ...


@runtime_checkable
class CurationRepo(Protocol):
    def get(self, scope: TenantScope, project_id: str) -> CurationRecord | None: ...
    def put(self, record: CurationRecord) -> CurationRecord: ...


@runtime_checkable
class StoryboardRepo(Protocol):
    def get(self, scope: TenantScope, project_id: str) -> StoryboardRecord | None: ...
    def put(self, record: StoryboardRecord) -> StoryboardRecord: ...


@runtime_checkable
class GateRepo(Protocol):
    def put(self, approval: GateApproval) -> GateApproval: ...
    def latest(self, scope: TenantScope, project_id: str, gate: str) -> GateApproval | None: ...
    def history(self, scope: TenantScope, project_id: str) -> list[GateApproval]: ...


@runtime_checkable
class JobRepo(Protocol):
    def put(self, job: JobRecord) -> JobRecord: ...
    def get(self, scope: TenantScope, job_id: str) -> JobRecord | None: ...
    def for_project(self, scope: TenantScope, project_id: str) -> list[JobRecord]: ...
    def active(self, scope: TenantScope) -> list[JobRecord]: ...


@runtime_checkable
class EscalationRepo(Protocol):
    def for_job(self, scope: TenantScope, job_id: str) -> list[EscalationRecord]: ...
    def put(self, record: EscalationRecord) -> EscalationRecord: ...


@runtime_checkable
class EscalationResolutionRepo(Protocol):
    """The decisions a human made on escalated clips. **Written by this section**, unlike the
    escalations themselves — S6/S7 raise an escalation, a person resolves it."""

    def put(self, record: EscalationResolution) -> EscalationResolution: ...
    def for_job(self, scope: TenantScope, job_id: str) -> list[EscalationResolution]: ...
    def for_clip(
        self, scope: TenantScope, job_id: str, clip_id: str
    ) -> EscalationResolution | None: ...


@runtime_checkable
class RenditionRepo(Protocol):
    def for_job(self, scope: TenantScope, job_id: str) -> list[RenditionRecord]: ...
    def put(self, record: RenditionRecord) -> RenditionRecord: ...


@runtime_checkable
class IngestSink(Protocol):
    """Where uploads and Drive pulls go. S2 owns what happens next; `POST assets` returns 202."""

    def accept_upload(
        self, scope: TenantScope, project_id: str, filenames: list[str]
    ) -> list[str]: ...
    def accept_drive_folder(self, scope: TenantScope, project_id: str, folder_id: str) -> str: ...
    def forget_asset(self, scope: TenantScope, asset_id: str, reason: str) -> None: ...


@runtime_checkable
class Replanner(Protocol):
    """S4's front door for a storyboard edit. **The API never plans.**

    Saving an edit is a re-plan, not a field update: a changed running order changes which *pairs*
    of photos exist, and therefore which transitions are even eligible, what each clip's prompt
    says and — because a device can change a clip's duration — what the film costs. None of that is
    the API's arithmetic, and `docs/08 §3` bars this section from pipeline internals.

    So the route in, the route out, and every objection to it come from the owning section. What
    the API does either side of this call is authorise, persist, price and project.
    """

    def replan(
        self, scope: TenantScope, current: StoryboardRecord, edit: StoryboardEdit
    ) -> StoryboardRecord:
        """Re-plan `current` with the user's order and choices applied.

        Raises `ValueError` for an edit that cannot be honoured — an unknown photo id, a repeated
        one, an omitted one, an unknown `device_id`, two choices for the same join. Every one of
        those is silent data loss if it is repaired by guessing: an omitted photo would vanish from
        the user's film without anyone saying so.
        """
        ...


@runtime_checkable
class JobLauncher(Protocol):
    """The orchestrator's front door. The API never runs a step itself."""

    def launch(self, request: LaunchRequest) -> None: ...
    def cancel(self, scope: TenantScope, job_id: str) -> None: ...
    def resolve_escalation(self, resolution: EscalationResolution) -> None:
        """Tell the orchestrator a paused job's outstanding decision has been made.

        Not a `launch`: nothing is generated and nothing is charged. It exists because the job sits
        at `paused`/`awaiting_input` waiting on precisely this, and un-pausing the record without
        telling the section that owns the state machine would leave a job that *looks* runnable and
        never runs.
        """
        ...
