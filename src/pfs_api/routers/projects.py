"""Projects and assets — the free side of the paywall.

Upload and curation cost us only VLM calls, so they are deliberately free (`docs/06 §5.0`). No
entitlement check appears anywhere in this module, and that absence is the design.
"""

from __future__ import annotations

import importlib.util
from typing import Any

from fastapi import APIRouter, Request, Response, status

from ..deps import Caller, Ctx
from ..errors import ApiError, ContractViolation, NotFound
from ..projections import project_project
from ..records import ConsentRecord, ProjectRecord, ProjectStatus
from ..schemas import CreateProjectRequest, Project

router = APIRouter(tags=["projects"])


class FormParsingUnavailable(ApiError):
    """503 — multipart parsing needs `python-multipart`, which is not installed in this build.

    Starlette raises a bare `AssertionError` deep inside `request.form()` when the library is
    missing, which would surface as an opaque 500. A deployment problem should say what is missing,
    so it is detected up front and named. The JSON (Drive folder) branch is unaffected.
    """

    status_code = 503
    #: Not `internal`: the deployment is missing a package, which is a specific and fixable thing
    #: for whoever runs the process. The message already names it.
    rule_id = "dependency_unavailable"


def _form_parsing_available() -> bool:
    return any(
        importlib.util.find_spec(name) is not None for name in ("multipart", "python_multipart")
    )


def _current_job_id(ctx: Ctx, caller: Caller, project_id: str) -> str | None:
    """The job generating this project, if one is running.

    A project can have had several jobs over its life, so this is the newest **live** one — running,
    paused or still setting up. `JobRepo.active` is the same liveness set the plan's concurrency
    limit counts, which keeps "a job is running" meaning one thing in this section. Ties break on
    creation time, newest first: a paused job and a fresh one both being live is exactly the case a
    client cannot resolve for itself.
    """
    live = {j.id for j in ctx.jobs.active(caller.scope)}
    candidates = [j for j in ctx.jobs.for_project(caller.scope, project_id) if j.id in live]
    if not candidates:
        return None
    return max(candidates, key=lambda j: (j.created_at, j.id)).id


@router.post(
    "/projects",
    response_model=Project,
    status_code=status.HTTP_201_CREATED,
    response_model_exclude_none=True,
)
def create_project(body: CreateProjectRequest, ctx: Ctx, caller: Caller) -> Project:
    """`rights_attested` is blocking: a false value is rejected, never recorded as a warning.

    The attestation is the legal basis for processing photographs of identifiable people
    (`docs/05`), so it is stored as a `ConsentRecord` with the actor and the moment — an
    attestation nobody can attribute is not one.
    """
    if not body.rights_attested:
        raise ContractViolation.single(
            "consent.rights_attested",
            "the uploader must attest they hold rights and consent for the people depicted",
            repair="re-submit with rights_attested=true once the attestation is genuinely held",
        )
    now = ctx.clock.now()
    project = ctx.projects.put(
        ProjectRecord(
            id=ctx.ids.next("prj"),
            tenant_id=caller.tenant_id,
            name=body.name,
            policy_pack_id=body.policy_pack_id,
            target_runtime_s=body.target_runtime_s,
            status=ProjectStatus.CREATED,
            created_at=now,
            created_by=caller.user_id,
        )
    )
    ctx.consents.put(
        ConsentRecord(
            id=ctx.ids.next("con"),
            tenant_id=caller.tenant_id,
            project_id=project.id,
            attested_by=caller.user_id,
            attested_at=now,
        )
    )
    return project_project(project)


@router.get("/projects", response_model=list[Project], response_model_exclude_none=True)
def list_projects(ctx: Ctx, caller: Caller) -> list[Project]:
    """Carries `current_job_id`, which is what makes a running film reachable after a reload.

    This list plus that field is the whole cold-start path: `POST /jobs` is the only other place a
    job id appears and there is no `GET /jobs`, so without it a client has to remember the mapping
    itself — server state kept in `localStorage`, lost on a device switch (AC-M2-16).
    """
    return [
        project_project(p, current_job_id=_current_job_id(ctx, caller, p.id))
        for p in ctx.projects.list(caller.scope)
    ]


@router.post("/projects/{projectId}/assets", status_code=status.HTTP_202_ACCEPTED)
async def add_assets(
    projectId: str,  # camelCase path parameter, fixed by openapi.yaml
    request: Request,
    ctx: Ctx,
    caller: Caller,
) -> dict[str, Any]:
    """Multipart upload **or** a read-only Drive folder attachment.

    One path, two content types (`openapi.yaml`), so the body is dispatched on `Content-Type`
    rather than through two mutually exclusive optional parameters.

    A Drive pull does **not** avoid processing: anchors are cropped and uploaded to the model API
    regardless, and originals are deleted after the retention window. That is stated in the
    contract and repeated here because it is the thing users assume otherwise.
    """
    project = ctx.projects.get(caller.scope, projectId)
    if project is None:
        raise NotFound("project", projectId)

    content_type = request.headers.get("content-type", "")
    accepted: dict[str, Any]
    if content_type.startswith("multipart/form-data"):
        if not _form_parsing_available():
            raise FormParsingUnavailable(
                "multipart upload requires the python-multipart package; attach a Drive folder "
                "with application/json instead, or install it"
            )
        form = await request.form()
        filenames = [
            getattr(v, "filename", None) or "unnamed"
            for k, v in form.multi_items()
            if k == "files"
        ]
        if not filenames:
            raise ContractViolation.single("assets.empty", "no files in the upload")
        ctx.ingest.accept_upload(caller.scope, projectId, filenames)
        accepted = {"accepted": len(filenames), "kind": "upload"}
    else:
        payload = await request.json()
        folder_id = str(payload.get("drive_folder_id") or "")
        if not folder_id:
            raise ContractViolation.single(
                "assets.empty", "provide files (multipart) or drive_folder_id (json)"
            )
        ctx.ingest.accept_drive_folder(caller.scope, projectId, folder_id)
        accepted = {"accepted": 1, "kind": "drive_folder"}

    project.status = ProjectStatus.INGESTING
    ctx.projects.put(project)
    return accepted


@router.delete(
    "/projects/{projectId}/assets/{assetId}",
    status_code=status.HTTP_204_NO_CONTENT,
    response_class=Response,
)
def delete_asset(
    projectId: str,  # camelCase path parameter, fixed by openapi.yaml
    assetId: str,  # camelCase path parameter, fixed by openapi.yaml
    ctx: Ctx,
    caller: Caller,
) -> Response:
    """Also the per-person opt-out (`openapi.yaml`).

    So it propagates to ingest rather than only hiding a thumbnail: an opt-out that leaves the
    anchor in place has not honoured anything.
    """
    project = ctx.projects.get(caller.scope, projectId)
    if project is None:
        raise NotFound("project", projectId)
    asset = ctx.assets.get(caller.scope, assetId)
    if asset is None or asset.project_id != projectId or asset.deleted:
        raise NotFound("asset", assetId)
    asset.deleted = True
    asset.deleted_reason = "removed by user (asset removal / person opt-out)"
    ctx.assets.put(asset)
    ctx.ingest.forget_asset(caller.scope, assetId, asset.deleted_reason)
    project.asset_count = len(ctx.assets.for_project(caller.scope, projectId))
    ctx.projects.put(project)
    return Response(status_code=status.HTTP_204_NO_CONTENT)
