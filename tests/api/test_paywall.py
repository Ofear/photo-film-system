"""Free access ends exactly at Gate B — and every operation in `openapi.yaml` is exercised.

Two things are asserted here that no single-path test can:

1. **The whole free journey works on an empty account.** One walkthrough with no subscription and a
   zero balance: create, upload, curate, approve Gate A, read the storyboard with its quote. Then
   the first paid call fails with a shortfall. That is the paywall, demonstrated rather than
   described (`docs/06 §5.0`).
2. **Coverage.** `openapi.yaml` is parsed and every `operationId` in it must appear in this file's
   coverage map with a route that answers. A path added to the contract that S9 never implemented
   fails here rather than in someone else's integration.
"""

from __future__ import annotations

from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from pfs_api.container import Container
from pfs_api.entitlements import FREE_OPERATIONS, PAID_OPERATIONS, is_paid

from .conftest import CEILING_AT_2, Actor, Ready, Seeder

CONTRACT = Path(__file__).resolve().parents[2] / "openapi.yaml"


def _operation_ids() -> set[str]:
    """Scraped rather than YAML-parsed: no yaml dependency is installed, and `operationId:` lines
    are unambiguous in this document."""
    found = set()
    for line in CONTRACT.read_text(encoding="utf-8").splitlines():
        stripped = line.strip()
        if stripped.startswith("operationId:"):
            found.add(stripped.split(":", 1)[1].strip())
    return found


#: operationId -> (method, path template). The single list of what S9 must answer.
COVERAGE: dict[str, tuple[str, str]] = {
    "createProject": ("POST", "/api/v1/projects"),
    "listProjects": ("GET", "/api/v1/projects"),
    "addAssets": ("POST", "/api/v1/projects/{projectId}/assets"),
    "deleteAsset": ("DELETE", "/api/v1/projects/{projectId}/assets/{assetId}"),
    "getCuration": ("GET", "/api/v1/projects/{projectId}/curation"),
    "approveCuration": ("POST", "/api/v1/projects/{projectId}/curation"),
    "getStoryboard": ("GET", "/api/v1/projects/{projectId}/storyboard"),
    "editStoryboard": ("PUT", "/api/v1/projects/{projectId}/storyboard"),
    "approveStoryboard": ("POST", "/api/v1/projects/{projectId}/storyboard"),
    "createJob": ("POST", "/api/v1/jobs"),
    "getJob": ("GET", "/api/v1/jobs/{jobId}"),
    "cancelJob": ("DELETE", "/api/v1/jobs/{jobId}"),
    "regenerateClip": ("POST", "/api/v1/jobs/{jobId}/clips/{clipId}/regenerate"),
    "listEscalations": ("GET", "/api/v1/jobs/{jobId}/escalations"),
    "resolveEscalation": ("POST", "/api/v1/jobs/{jobId}/clips/{clipId}/escalation"),
    "listRenders": ("GET", "/api/v1/jobs/{jobId}/renders"),
    "getCredits": ("GET", "/api/v1/credits"),
    "getLedger": ("GET", "/api/v1/credits/ledger"),
}


def test_every_operation_in_the_contract_is_covered() -> None:
    """The contract is frozen and read-only for this section, so it is the input, not the output."""
    assert _operation_ids() == set(COVERAGE)


def test_the_free_paid_split_partitions_the_contract_and_nothing_defaults_to_free() -> None:
    """Both halves are written out, so a new operation is *unclassified* rather than free.

    "Everything else is free" is the wrong default in the one direction that costs real money: a
    generating operation added to the contract would inherit free access silently.
    """
    operations = _operation_ids()
    assert operations == PAID_OPERATIONS | FREE_OPERATIONS
    assert not PAID_OPERATIONS & FREE_OPERATIONS
    assert all(is_paid(op) is (op in PAID_OPERATIONS) for op in operations)
    with pytest.raises(KeyError):
        is_paid("someFutureGeneratingOperation")


def test_resolving_an_escalation_is_on_the_free_side() -> None:
    """The point of the operation. Clearing an escalation used to require `regenerateClip`, which is
    charged, so a user had to pay to say "this clip is fine" (AC-M2-15, AC-G-04)."""
    assert is_paid("resolveEscalation") is False


@pytest.mark.parametrize("operation_id", sorted(COVERAGE))
def test_every_operation_answers(
    operation_id: str,
    client: TestClient,
    container: Container,
    seed: Seeder,
    acme: Actor,
) -> None:
    """Each operation is reached with a real request and must not 404, 405 or 500.

    Deliberately not asserting each success code — the dedicated path tests do that. This asserts
    the weaker but broader thing: nothing in the contract is unrouted or crashes.
    """
    method, template = COVERAGE[operation_id]
    project = seed.project(acme)
    assets = seed.assets(acme, project.id)
    seed.curation(acme, project.id, assets)
    seed.storyboard(acme, project.id)
    seed.subscribe(acme, "studio")
    job = seed.job(acme, project.id)
    seed.escalation(acme, job.id)
    seed.rendition(acme, job.id)
    container.gates.put(
        _approval(container, acme, project.id, gate="a"),
    )
    container.gates.put(
        _approval(container, acme, project.id, gate="b", retry_budget=2, ceiling=CEILING_AT_2),
    )

    path = (
        template.replace("{projectId}", project.id)
        .replace("{assetId}", assets[0].id)
        .replace("{jobId}", job.id)
        .replace("{clipId}", "clip01")
    )
    body = {
        "createProject": {"name": "x", "rights_attested": True},
        "approveStoryboard": {"retry_budget_per_clip": 2},
        "createJob": {"project_id": project.id},
        "addAssets": {"drive_folder_id": "1AbC"},
    }.get(operation_id, {})

    response = client.request(method, path, json=body, headers=acme.headers)

    assert response.status_code not in {404, 405, 500}, (
        f"{operation_id} ({method} {path}) returned {response.status_code}: {response.text}"
    )


def test_the_whole_free_journey_works_with_no_subscription_and_no_credits(
    client: TestClient, container: Container, seed: Seeder, acme: Actor
) -> None:
    """Upload, curation and the storyboard cost us only VLM calls, so they are free — and this is
    the best conversion point in the product, because the user has just seen what they are buying.
    """
    created = client.post(
        "/api/v1/projects",
        json={"name": "Rosh Hashanah 2026", "rights_attested": True},
        headers=acme.headers,
    )
    assert created.status_code == 201
    project_id = created.json()["id"]

    assert client.get("/api/v1/projects", headers=acme.headers).status_code == 200
    assert (
        client.post(
            f"/api/v1/projects/{project_id}/assets",
            json={"drive_folder_id": "1AbCdEf"},
            headers=acme.headers,
        ).status_code
        == 202
    )

    assets = seed.assets(acme, project_id, count=4)
    seed.curation(acme, project_id, assets)
    assert (
        client.get(f"/api/v1/projects/{project_id}/curation", headers=acme.headers).status_code
        == 200
    )
    assert client.request(
        "DELETE",
        f"/api/v1/projects/{project_id}/assets/{assets[0].id}",
        headers=acme.headers,
    ).status_code == 204
    assert client.post(
        f"/api/v1/projects/{project_id}/curation", json={}, headers=acme.headers
    ).status_code == 200

    seed.storyboard(acme, project_id)
    storyboard = client.get(
        f"/api/v1/projects/{project_id}/storyboard", headers=acme.headers
    )
    assert storyboard.status_code == 200
    assert storyboard.json()["quote"]["ceiling_credits"] == CEILING_AT_2

    assert client.get("/api/v1/credits", headers=acme.headers).json()["available"] == 0

    # The very next step is the first paid one.
    refused = client.post(
        f"/api/v1/projects/{project_id}/storyboard",
        json={"retry_budget_per_clip": 2},
        headers=acme.headers,
    )
    assert refused.status_code == 402
    assert refused.json()["shortfall_credits"] == CEILING_AT_2


@pytest.mark.parametrize("operation_id", sorted(PAID_OPERATIONS))
def test_every_paid_operation_refuses_an_empty_account(
    operation_id: str,
    client: TestClient,
    container: Container,
    seed: Seeder,
    acme: Actor,
) -> None:
    """The three paid operations, each refused with a 402 carrying the shortfall.

    A bare refusal would leave the UI with nothing to offer; the number is the point.
    """
    project = seed.project(acme)
    assets = seed.assets(acme, project.id)
    seed.curation(acme, project.id, assets)
    seed.storyboard(acme, project.id)
    job = seed.job(acme, project.id)
    container.gates.put(_approval(container, acme, project.id, gate="a"))
    container.gates.put(
        _approval(container, acme, project.id, gate="b", retry_budget=2, ceiling=CEILING_AT_2)
    )

    method, path, body = {
        "approveStoryboard": (
            "POST",
            f"/api/v1/projects/{project.id}/storyboard",
            {"retry_budget_per_clip": 2},
        ),
        "createJob": ("POST", "/api/v1/jobs", {"project_id": project.id}),
        "regenerateClip": (
            "POST",
            f"/api/v1/jobs/{job.id}/clips/clip01/regenerate",
            {},
        ),
    }[operation_id]

    response = client.request(method, path, json=body, headers=acme.headers)

    assert response.status_code == 402, response.text
    payload = response.json()
    assert payload["reason"] == "no_subscription"
    assert payload["available_credits"] == 0
    assert payload["required_credits"] > 0
    assert payload["shortfall_credits"] == payload["required_credits"]


def test_nothing_is_reserved_or_charged_by_a_refused_paid_operation(
    client: TestClient, container: Container, seed: Seeder, ready: Ready
) -> None:
    """A 402 must be free of side effects, or a user who cannot pay still loses credits."""
    client.post(
        f"/api/v1/projects/{ready.project_id}/storyboard",
        json={"retry_budget_per_clip": 2},
        headers=ready.actor.headers,
    )
    balances = container.credits.balances(ready.actor.scope)
    assert (balances.settled, balances.available, balances.open_reservations) == (0, 0, 0)
    assert container.credits.ledger_rows(ready.actor.scope) == []
    assert container.launcher.launched == []  # type: ignore[attr-defined]


def _approval(
    container: Container,
    actor: Actor,
    project_id: str,
    *,
    gate: str,
    retry_budget: int | None = None,
    ceiling: int | None = None,
):
    from pfs_api.records import GateApproval

    return GateApproval(
        id=container.ids.next(f"gt{gate}"),
        tenant_id=actor.tenant_id,
        project_id=project_id,
        gate=gate,
        approved=True,
        actor=actor.user_id,
        at=container.clock.now(),
        retry_budget_per_clip=retry_budget,
        accept_ceiling_credits=ceiling,
    )
