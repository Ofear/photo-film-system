"""`openapi.yaml`: createProject, listProjects, addAssets, deleteAsset.

All four are free. No entitlement check appears in this file, and that is the paywall design, not an
omission (`docs/06 §5.0`).
"""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from pfs_api.container import Container
from pfs_api.records import JobStatus, ProjectStatus
from pfs_api.routers.projects import _form_parsing_available

from .conftest import Actor, Seeder


def test_create_project_returns_201_and_the_contract_shape(
    client: TestClient, acme: Actor
) -> None:
    response = client.post(
        "/api/v1/projects",
        json={
            "name": "Rosh Hashanah 2026",
            "policy_pack_id": "brand",
            "target_runtime_s": 165,
            "rights_attested": True,
        },
        headers=acme.headers,
    )
    assert response.status_code == 201
    body = response.json()
    assert set(body) == {"id", "name", "status", "policy_pack_id", "asset_count"}
    assert (body["status"], body["policy_pack_id"], body["asset_count"]) == (
        "created",
        "brand",
        0,
    )


def test_create_project_records_a_consent_record_with_the_actor(
    client: TestClient, container: Container, acme: Actor
) -> None:
    """The attestation is the legal basis for processing photos of identifiable people
    (`docs/05`), so it is attributable: who attested, and when."""
    project_id = client.post(
        "/api/v1/projects",
        json={"name": "film", "rights_attested": True},
        headers=acme.headers,
    ).json()["id"]
    records = container.consents.for_project(acme.scope, project_id)
    assert len(records) == 1
    assert (records[0].attested_by, records[0].rights_attested) == (acme.user_id, True)


def test_a_false_rights_attestation_is_rejected_with_422(
    client: TestClient, container: Container, acme: Actor
) -> None:
    """Blocking, not advisory. Nothing is created, so there is no half-built project to clean up."""
    response = client.post(
        "/api/v1/projects",
        json={"name": "film", "rights_attested": False},
        headers=acme.headers,
    )
    assert response.status_code == 422
    assert response.json()["violations"][0]["rule_id"] == "consent.rights_attested"
    assert container.projects.list(acme.scope) == []


def test_a_missing_rights_attestation_is_rejected(client: TestClient, acme: Actor) -> None:
    """`required: [name, rights_attested]`. Defaulting it to true would be forging an attestation."""
    response = client.post("/api/v1/projects", json={"name": "film"}, headers=acme.headers)
    assert response.status_code == 422


def test_list_projects_returns_the_tenants_projects(client: TestClient, acme: Actor) -> None:
    for name in ("one", "two"):
        client.post(
            "/api/v1/projects", json={"name": name, "rights_attested": True}, headers=acme.headers
        )
    body = client.get("/api/v1/projects", headers=acme.headers).json()
    assert [p["name"] for p in body] == ["one", "two"]


def test_uploading_files_is_accepted_for_ingest(
    client: TestClient, container: Container, seed: Seeder, acme: Actor
) -> None:
    project = seed.project(acme, status=ProjectStatus.CREATED)
    response = client.post(
        f"/api/v1/projects/{project.id}/assets",
        files=[
            ("files", ("image139.jpg", b"jpegbytes", "image/jpeg")),
            ("files", ("image140.jpg", b"jpegbytes", "image/jpeg")),
        ],
        headers=acme.headers,
    )
    assert response.status_code == 202
    assert response.json() == {"accepted": 2, "kind": "upload"}
    assert container.ingest.uploads == [  # type: ignore[attr-defined]
        (acme.tenant_id, project.id, ["image139.jpg", "image140.jpg"])
    ]
    assert container.projects.get(acme.scope, project.id).status is ProjectStatus.INGESTING


def test_attaching_a_drive_folder_is_accepted_for_ingest(
    client: TestClient, container: Container, seed: Seeder, acme: Actor
) -> None:
    """A Drive pull does not avoid processing: anchors are cropped and uploaded to the model API
    regardless, and originals are deleted after the retention window (`openapi.yaml`)."""
    project = seed.project(acme, status=ProjectStatus.CREATED)
    response = client.post(
        f"/api/v1/projects/{project.id}/assets",
        json={"drive_folder_id": "1AbCdEf"},
        headers=acme.headers,
    )
    assert response.status_code == 202
    assert response.json() == {"accepted": 1, "kind": "drive_folder"}
    assert container.ingest.drive_folders == [  # type: ignore[attr-defined]
        (acme.tenant_id, project.id, "1AbCdEf")
    ]


def test_an_empty_upload_is_a_422(client: TestClient, seed: Seeder, acme: Actor) -> None:
    project = seed.project(acme)
    response = client.post(
        f"/api/v1/projects/{project.id}/assets", json={}, headers=acme.headers
    )
    assert response.status_code == 422
    assert response.json()["violations"][0]["rule_id"] == "assets.empty"


def test_a_multipart_body_with_no_files_is_a_422(
    client: TestClient, seed: Seeder, acme: Actor
) -> None:
    project = seed.project(acme)
    response = client.post(
        f"/api/v1/projects/{project.id}/assets",
        files=[("other", ("x.txt", b"x", "text/plain"))],
        headers=acme.headers,
    )
    assert response.status_code == 422


@pytest.mark.skipif(
    _form_parsing_available(), reason="only meaningful when the parser is absent"
)
def test_multipart_upload_without_the_parser_says_what_is_missing(
    client: TestClient, seed: Seeder, acme: Actor
) -> None:
    """A missing deployment dependency must name itself, not surface as an opaque 500."""
    project = seed.project(acme)
    response = client.post(
        f"/api/v1/projects/{project.id}/assets",
        files=[("files", ("image139.jpg", b"jpegbytes", "image/jpeg"))],
        headers=acme.headers,
    )
    assert response.status_code == 503
    [violation] = response.json()["violations"]
    assert violation["rule_id"] == "dependency_unavailable"
    assert "python-multipart" in violation["message"]


def test_uploading_to_an_unknown_project_is_a_404(client: TestClient, acme: Actor) -> None:
    response = client.post(
        "/api/v1/projects/prj_nope/assets", json={"drive_folder_id": "x"}, headers=acme.headers
    )
    assert response.status_code == 404


def test_deleting_an_asset_returns_204_and_propagates_the_opt_out(
    client: TestClient, container: Container, seed: Seeder, acme: Actor
) -> None:
    """This path is also the per-person opt-out. Hiding a thumbnail while the anchor stays in place
    has not honoured anything, so removal reaches ingest."""
    project = seed.project(acme)
    assets = seed.assets(acme, project.id, count=3)
    response = client.request(
        "DELETE",
        f"/api/v1/projects/{project.id}/assets/{assets[0].id}",
        headers=acme.headers,
    )
    assert response.status_code == 204
    assert response.content == b""
    assert container.assets.get(acme.scope, assets[0].id).deleted is True
    assert container.ingest.forgotten[0][:2] == (acme.tenant_id, assets[0].id)  # type: ignore[attr-defined]
    assert container.projects.get(acme.scope, project.id).asset_count == 2


def test_deleting_the_same_asset_twice_is_a_404(
    client: TestClient, seed: Seeder, acme: Actor
) -> None:
    project = seed.project(acme)
    assets = seed.assets(acme, project.id, count=2)
    path = f"/api/v1/projects/{project.id}/assets/{assets[0].id}"
    assert client.request("DELETE", path, headers=acme.headers).status_code == 204
    assert client.request("DELETE", path, headers=acme.headers).status_code == 404


def test_deleting_another_tenants_asset_is_a_404(
    client: TestClient, seed: Seeder, acme: Actor, rival: Actor
) -> None:
    project = seed.project(acme)
    assets = seed.assets(acme, project.id, count=2)
    response = client.request(
        "DELETE",
        f"/api/v1/projects/{project.id}/assets/{assets[0].id}",
        headers=rival.headers,
    )
    assert response.status_code == 404


def test_a_project_carries_its_running_jobs_id(
    client: TestClient, container: Container, seed: Seeder, acme: Actor
) -> None:
    """`current_job_id` is the only route back to a running film after a reload (AC-M2-16).

    `POST /jobs` is the one place a job id ever appears, there is no `GET /jobs`, and
    `status == generating` says a job exists but not which one. Without this field a client has to
    remember the mapping itself — server state in `localStorage`, lost on a device switch.
    """
    project = seed.project(acme)
    job = seed.job(acme, project.id)

    listed = client.get("/api/v1/projects", headers=acme.headers).json()

    assert [p["current_job_id"] for p in listed if p["id"] == project.id] == [job.id]


def test_a_project_with_no_running_job_omits_the_field_rather_than_nulling_it(
    client: TestClient, seed: Seeder, acme: Actor
) -> None:
    """A null would let "no job" be misread as "a job with an empty id" by a client that only checks
    for the key."""
    seed.project(acme)

    listed = client.get("/api/v1/projects", headers=acme.headers).json()

    assert all("current_job_id" not in p for p in listed)


def test_a_finished_jobs_id_is_not_reported_as_current(
    client: TestClient, container: Container, seed: Seeder, acme: Actor
) -> None:
    """"Current" means live. A completed job's id would send a client to a progress screen for a film
    that is already delivered."""
    project = seed.project(acme)
    job = seed.job(acme, project.id, status=JobStatus.COMPLETE)

    listed = client.get("/api/v1/projects", headers=acme.headers).json()

    assert all("current_job_id" not in p for p in listed)
    assert container.jobs.get(acme.scope, job.id).status is JobStatus.COMPLETE


def test_a_paused_job_is_still_the_current_one(
    client: TestClient, container: Container, seed: Seeder, acme: Actor
) -> None:
    """A paused job is precisely the case a reload has to survive: `openapi.yaml`'s own preamble says
    a job can pause "potentially for days", which will outlive the tab that started it."""
    project = seed.project(acme)
    job = seed.job(acme, project.id, status=JobStatus.PAUSED)

    listed = client.get("/api/v1/projects", headers=acme.headers).json()

    assert [p["current_job_id"] for p in listed if p["id"] == project.id] == [job.id]


def test_another_tenants_job_is_never_reported_as_a_projects_current_job(
    client: TestClient, container: Container, seed: Seeder, acme: Actor, rival: Actor
) -> None:
    """Isolation asserted, not assumed — the lookup goes through the tenant scope like every other
    read in this section."""
    project = seed.project(acme)
    seed.job(acme, project.id)

    assert client.get("/api/v1/projects", headers=rival.headers).json() == []
