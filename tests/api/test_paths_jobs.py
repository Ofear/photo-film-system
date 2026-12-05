"""`openapi.yaml`: createJob, getJob, cancelJob, regenerateClip, listEscalations, listRenders."""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from pfs_api.billing.reservations import ReservationStatus
from pfs_api.container import Container
from pfs_api.records import JobStatus, ProjectStatus

from .conftest import (
    CEILING_AT_2,
    CREDITS_PER_CLIP_2K,
    SEGMENT_CEILING_AT_2,
    Actor,
    Ready,
    Seeder,
)


@pytest.fixture
def approved(client: TestClient, seed: Seeder, ready: Ready) -> Ready:
    """Through both gates, subscribed, ready to submit."""
    seed.subscribe(ready.actor, "studio")
    response = client.post(
        f"/api/v1/projects/{ready.project_id}/storyboard",
        json={"retry_budget_per_clip": 2},
        headers=ready.actor.headers,
    )
    assert response.status_code == 200
    return ready


def test_create_job_returns_202_and_the_job_shape(
    client: TestClient, approved: Ready
) -> None:
    response = client.post(
        "/api/v1/jobs",
        json={"project_id": approved.project_id, "draft": False},
        headers=approved.actor.headers,
    )
    assert response.status_code == 202
    body = response.json()
    assert body["status"] == "generating"
    assert body["progress"] == {
        "clips_total": 0,
        "clips_accepted": 0,
        "clips_generating": 0,
        "clips_escalated": 0,
    }
    assert body["spend"] == {
        "credits_consumed": 0,
        "credits_reserved": SEGMENT_CEILING_AT_2,
        "ceiling_credits": CEILING_AT_2,
    }


def test_create_job_reserves_the_first_segment_only(
    client: TestClient, container: Container, approved: Ready
) -> None:
    """Reserving the whole film up front would sequester credits a later segment will not need for
    an hour; reserving nothing would let a concurrent job take them (`docs/03 §1` rule 2)."""
    client.post(
        "/api/v1/jobs",
        json={"project_id": approved.project_id, "draft": False},
        headers=approved.actor.headers,
    )
    balances = container.credits.balances(approved.actor.scope)
    assert balances.open_reservations == SEGMENT_CEILING_AT_2
    reservation = container.reservations.open_for_tenant(approved.actor.scope)[0]  # type: ignore[attr-defined]
    assert reservation.segment_id == "seg0"
    assert reservation.estimate_basis["retry_budget_per_clip"] == 2
    assert reservation.expires_at is not None


def test_create_job_hands_the_orchestrator_ids_and_the_cap_only(
    client: TestClient, container: Container, approved: Ready
) -> None:
    """If this request grew a route, a spec or a prompt, the API would contain pipeline internals."""
    client.post(
        "/api/v1/jobs",
        json={"project_id": approved.project_id, "draft": True},
        headers=approved.actor.headers,
    )
    launched = container.launcher.launched[0]  # type: ignore[attr-defined]
    assert launched.project_id == approved.project_id
    assert (launched.draft, launched.retry_budget_per_clip) == (True, 2)
    assert launched.clip_id is None
    assert launched.reservation_id.startswith("res_")


def test_a_draft_pass_costs_the_user_less(
    client: TestClient, container: Container, approved: Ready
) -> None:
    """768P attempts are 1 credit/second instead of 1.625 — now the user's saving, not just ours."""
    client.post(
        "/api/v1/jobs",
        json={"project_id": approved.project_id, "draft": True},
        headers=approved.actor.headers,
    )
    balances = container.credits.balances(approved.actor.scope)
    assert balances.open_reservations == 3 * 5 * 2  # 3 clips x 5s at 768P x cap 2


def test_create_job_moves_the_project_to_generating(
    client: TestClient, container: Container, approved: Ready
) -> None:
    client.post(
        "/api/v1/jobs",
        json={"project_id": approved.project_id},
        headers=approved.actor.headers,
    )
    project = container.projects.get(approved.actor.scope, approved.project_id)
    assert project.status is ProjectStatus.GENERATING


def test_create_job_without_gate_b_is_a_422(
    client: TestClient, seed: Seeder, ready: Ready
) -> None:
    """The paywall is not the only gate: an unapproved plan has no agreed cap to bill against."""
    seed.subscribe(ready.actor, "studio")
    response = client.post(
        "/api/v1/jobs", json={"project_id": ready.project_id}, headers=ready.actor.headers
    )
    assert response.status_code == 422
    assert response.json()["violations"][0]["rule_id"] == "gate_b.not_approved"


def test_create_job_without_gate_a_is_a_422(
    client: TestClient, seed: Seeder, acme: Actor
) -> None:
    """Gate A stays mandatory — no film ships unattended (`CLAUDE.md` rule 8)."""
    project = seed.project(acme)
    seed.storyboard(acme, project.id)
    seed.subscribe(acme, "studio")
    response = client.post(
        "/api/v1/jobs", json={"project_id": project.id}, headers=acme.headers
    )
    assert response.status_code == 422
    assert response.json()["violations"][0]["rule_id"] == "gate_a.not_approved"


def test_create_job_after_a_gate_b_rejection_is_a_422(
    client: TestClient, seed: Seeder, ready: Ready
) -> None:
    """The latest decision wins: a rejection after an approval must not still be spendable."""
    seed.subscribe(ready.actor, "studio")
    client.post(
        f"/api/v1/projects/{ready.project_id}/storyboard",
        json={"retry_budget_per_clip": 2},
        headers=ready.actor.headers,
    )
    client.post(
        f"/api/v1/projects/{ready.project_id}/storyboard",
        json={"reject": True, "reason": "changed my mind about clip 3"},
        headers=ready.actor.headers,
    )
    response = client.post(
        "/api/v1/jobs", json={"project_id": ready.project_id}, headers=ready.actor.headers
    )
    assert response.status_code == 422


def test_create_job_without_a_subscription_is_refused_with_the_shortfall(
    client: TestClient, container: Container, seed: Seeder, ready: Ready
) -> None:
    """A cancelled subscription and a full wallet is still a refusal (`docs/06 §5.0`)."""
    seed.subscribe(ready.actor, "studio")
    client.post(
        f"/api/v1/projects/{ready.project_id}/storyboard",
        json={"retry_budget_per_clip": 2},
        headers=ready.actor.headers,
    )
    container.credits.cancel_subscription(ready.actor.scope)

    response = client.post(
        "/api/v1/jobs", json={"project_id": ready.project_id}, headers=ready.actor.headers
    )

    assert response.status_code == 402
    assert response.json()["reason"] == "no_subscription"
    assert response.json()["shortfall_credits"] == 0  # the credits are there; the plan is not
    assert container.credits.balances(ready.actor.scope).open_reservations == 0


def test_create_job_for_an_unknown_project_is_a_404(client: TestClient, acme: Actor) -> None:
    response = client.post(
        "/api/v1/jobs", json={"project_id": "prj_nope"}, headers=acme.headers
    )
    assert response.status_code == 404


def test_get_job_reports_progress_per_clip_and_live_spend(
    client: TestClient, container: Container, seed: Seeder, approved: Ready
) -> None:
    """Live spend is part of the user's protection: every auto-retry spends their money."""
    job = seed.job(approved.actor, approved.project_id)
    reservation = container.credits.reserve(
        approved.actor.scope,
        credits=SEGMENT_CEILING_AT_2,
        job_id=job.id,
        segment_id="seg0",
    )
    container.credits.consume(
        approved.actor.scope,
        credits=CREDITS_PER_CLIP_2K,
        generation_id="gen_1",
        reservation_id=reservation.id,
        note="accepted",
    )

    body = client.get(f"/api/v1/jobs/{job.id}", headers=approved.actor.headers).json()

    assert body["progress"] == {
        "clips_total": 3,
        "clips_accepted": 1,
        "clips_generating": 1,
        "clips_escalated": 1,
    }
    assert body["spend"] == {
        "credits_consumed": CREDITS_PER_CLIP_2K,
        "credits_reserved": SEGMENT_CEILING_AT_2 - CREDITS_PER_CLIP_2K,
        "ceiling_credits": CEILING_AT_2,
    }


def test_get_job_signs_previews_and_contact_sheets(
    client: TestClient, container: Container, seed: Seeder, approved: Ready
) -> None:
    job = seed.job(approved.actor, approved.project_id)
    clips = client.get(f"/api/v1/jobs/{job.id}", headers=approved.actor.headers).json()["clips"]

    first = clips[0]
    assert container.signer.verify(first["preview_url"]) == job.clips[0].preview_key  # type: ignore[attr-defined]
    assert first["qc"]["verdict"] == "pass"
    assert first["qc"]["metrics"][0]["name"] == "join"
    # A clip that has not generated yet has no preview: an absent field, not a null and not a URL
    # that 404s. `openapi.yaml` enumerates no nulls, so a strict generated client would reject one.
    assert "preview_url" not in clips[1]
    assert "qc" not in clips[1]


def test_get_job_for_another_tenant_is_a_404(
    client: TestClient, seed: Seeder, approved: Ready, rival: Actor
) -> None:
    job = seed.job(approved.actor, approved.project_id)
    assert client.get(f"/api/v1/jobs/{job.id}", headers=rival.headers).status_code == 404


def test_get_unknown_job_is_a_404(client: TestClient, acme: Actor) -> None:
    assert client.get("/api/v1/jobs/job_nope", headers=acme.headers).status_code == 404


def test_cancelling_a_job_releases_its_open_reservations(
    client: TestClient, container: Container, seed: Seeder, approved: Ready
) -> None:
    """Credits already consumed stay consumed — the vendor billed us. Only the unspent remainder
    comes back, and it must, or a cancelled job sequesters the tenant's credits."""
    job = seed.job(approved.actor, approved.project_id)
    reservation = container.credits.reserve(
        approved.actor.scope, credits=SEGMENT_CEILING_AT_2, job_id=job.id, segment_id="seg0"
    )
    container.credits.consume(
        approved.actor.scope,
        credits=CREDITS_PER_CLIP_2K,
        generation_id="gen_1",
        reservation_id=reservation.id,
    )

    response = client.request("DELETE", f"/api/v1/jobs/{job.id}", headers=approved.actor.headers)

    assert response.status_code == 202
    assert response.json()["credits_released"] == SEGMENT_CEILING_AT_2 - CREDITS_PER_CLIP_2K
    assert container.jobs.get(approved.actor.scope, job.id).status is JobStatus.CANCELLED
    assert container.credits.balances(approved.actor.scope).open_reservations == 0
    assert reservation.status is ReservationStatus.CONSUMED
    assert container.launcher.cancelled == [(approved.actor.tenant_id, job.id)]  # type: ignore[attr-defined]


def test_a_crashed_jobs_reservation_expires_and_frees_the_credits(
    client: TestClient, container: Container, approved: Ready, clock
) -> None:
    """The crash case end to end: submit, lose the worker, and the credits come back on their own.

    Without this, a killed worker would sequester the segment's ceiling forever and the tenant would
    be locked out of their own balance with no way to tell why (`docs/03 §1` rule 3).
    """
    first = client.post(
        "/api/v1/jobs",
        json={"project_id": approved.project_id, "draft": False},
        headers=approved.actor.headers,
    )
    assert first.status_code == 202
    assert container.credits.balances(approved.actor.scope).open_reservations == (
        SEGMENT_CEILING_AT_2
    )

    clock.advance(25 * 3600)  # the worker never came back

    body = client.get("/api/v1/credits", headers=approved.actor.headers).json()
    assert body["open_reservations"] == 0
    assert body["available"] == 1200
    ledger = client.get("/api/v1/credits/ledger", headers=approved.actor.headers).json()
    assert (ledger[0]["kind"], ledger[0]["note"]) == ("release", "reservation expired")


def test_cancelling_an_unknown_job_is_a_404(client: TestClient, acme: Actor) -> None:
    assert (
        client.request("DELETE", "/api/v1/jobs/job_nope", headers=acme.headers).status_code == 404
    )


def test_regenerating_a_clip_is_charged_and_reserved(
    client: TestClient, container: Container, seed: Seeder, approved: Ready
) -> None:
    """Regeneration is taste, not a defect, so it goes through the same gate (`docs/06 §5.2`)."""
    job = seed.job(approved.actor, approved.project_id)

    response = client.post(
        f"/api/v1/jobs/{job.id}/clips/clip01/regenerate",
        json={"note": "the coat sweep is too fast", "device_family": "continuous_travel"},
        headers=approved.actor.headers,
    )

    assert response.status_code == 202
    body = response.json()
    assert body["credits_reserved"] == CREDITS_PER_CLIP_2K * 2  # one clip at the approved cap
    assert container.credits.balances(approved.actor.scope).open_reservations == body[
        "credits_reserved"
    ]
    launched = container.launcher.launched[-1]  # type: ignore[attr-defined]
    assert (launched.clip_id, launched.device_family) == ("clip01", "continuous_travel")
    assert launched.note == "the coat sweep is too fast"


def test_regenerating_without_the_credits_is_a_402(
    client: TestClient, container: Container, seed: Seeder, ready: Ready
) -> None:
    seed.subscribe(ready.actor, "studio", grant=False)
    container.credits.grant(ready.actor.scope, 3)
    job = seed.job(ready.actor, ready.project_id)

    response = client.post(
        f"/api/v1/jobs/{job.id}/clips/clip01/regenerate", json={}, headers=ready.actor.headers
    )

    assert response.status_code == 402
    assert response.json() == {
        "reason": "insufficient_credits",
        "required_credits": CREDITS_PER_CLIP_2K * 2,
        "available_credits": 3,
        "shortfall_credits": CREDITS_PER_CLIP_2K * 2 - 3,
    }


def test_regenerating_an_unknown_clip_is_a_404(
    client: TestClient, seed: Seeder, approved: Ready
) -> None:
    job = seed.job(approved.actor, approved.project_id)
    response = client.post(
        f"/api/v1/jobs/{job.id}/clips/clip99/regenerate", json={}, headers=approved.actor.headers
    )
    assert response.status_code == 404


def test_regenerating_on_an_unknown_job_is_a_404(client: TestClient, acme: Actor) -> None:
    response = client.post(
        "/api/v1/jobs/job_nope/clips/clip01/regenerate", json={}, headers=acme.headers
    )
    assert response.status_code == 404


def test_escalations_carry_the_sheet_the_reason_and_the_cost_of_each_option(
    client: TestClient, container: Container, seed: Seeder, approved: Ready
) -> None:
    """Hitting the cap escalates to the user; it never silently continues past the approved
    number (`docs/06 §5.2` ①)."""
    job = seed.job(approved.actor, approved.project_id)
    escalation = seed.escalation(approved.actor, job.id)

    body = client.get(
        f"/api/v1/jobs/{job.id}/escalations", headers=approved.actor.headers
    ).json()

    assert len(body) == 1
    assert body[0]["clip_id"] == "clip02"
    assert body[0]["explanation"] == "the last 2.7 seconds are frozen"
    assert body[0]["options"][0]["credit_cost"] == 8
    assert container.signer.verify(body[0]["contact_sheet_url"]) == escalation.contact_sheet_key  # type: ignore[attr-defined]


def test_escalations_for_an_unknown_job_is_a_404(client: TestClient, acme: Actor) -> None:
    assert (
        client.get("/api/v1/jobs/job_nope/escalations", headers=acme.headers).status_code == 404
    )


def test_escalations_are_empty_when_nothing_hit_the_cap(
    client: TestClient, seed: Seeder, approved: Ready
) -> None:
    job = seed.job(approved.actor, approved.project_id)
    assert client.get(
        f"/api/v1/jobs/{job.id}/escalations", headers=approved.actor.headers
    ).json() == []


def test_renders_are_returned_as_signed_urls(
    client: TestClient, container: Container, seed: Seeder, approved: Ready
) -> None:
    job = seed.job(approved.actor, approved.project_id)
    rendition = seed.rendition(approved.actor, job.id)

    body = client.get(f"/api/v1/jobs/{job.id}/renders", headers=approved.actor.headers).json()

    assert body[0]["kind"] == "master"
    assert body[0]["bitrate_kbps"] == 12000
    assert container.signer.verify(body[0]["url"]) == rendition.storage_key  # type: ignore[attr-defined]


def test_renders_for_an_unknown_job_is_a_404(client: TestClient, acme: Actor) -> None:
    assert client.get("/api/v1/jobs/job_nope/renders", headers=acme.headers).status_code == 404


def test_renders_of_another_tenants_job_are_invisible(
    client: TestClient, seed: Seeder, approved: Ready, rival: Actor
) -> None:
    job = seed.job(approved.actor, approved.project_id)
    seed.rendition(approved.actor, job.id)
    assert (
        client.get(f"/api/v1/jobs/{job.id}/renders", headers=rival.headers).status_code == 404
    )


def test_a_clip_carries_the_two_facts_that_price_an_attempt(
    client: TestClient, seed: Seeder, approved: Ready
) -> None:
    """`duration_s` x `credit_multiplier(resolution)` is the cost of one attempt (AC-M2-14).

    `regenerateClip` is charged and can 402, and its price was previously not computable from this
    response at all — the duration lived only on `ClipPlan` in the Gate B storyboard, a different
    endpoint, for a project that may have been re-planned since.
    """
    job = seed.job(approved.actor, approved.project_id)

    clips = client.get(f"/api/v1/jobs/{job.id}", headers=approved.actor.headers).json()["clips"]

    assert [(c["duration_s"], c["resolution"]) for c in clips] == [(5, "2k")] * len(clips)
    assert all(
        c["duration_s"] * 1.625 >= CREDITS_PER_CLIP_2K - 1 for c in clips
    )  # the figure the client would compute matches the one billing charges


def test_a_draft_job_prices_its_clips_at_the_draft_resolution(
    client: TestClient, container: Container, seed: Seeder, approved: Ready
) -> None:
    """The two resolutions differ by 1.625x, so reporting the wrong one is a 60% error on the number
    a confirm button names."""
    job = seed.job(approved.actor, approved.project_id)
    job.draft = True
    container.jobs.put(job)

    clips = client.get(f"/api/v1/jobs/{job.id}", headers=approved.actor.headers).json()["clips"]

    assert {c["resolution"] for c in clips} == {"768p"}


def test_what_a_clip_run_recorded_beats_what_the_storyboard_planned(
    client: TestClient, container: Container, seed: Seeder, approved: Ready
) -> None:
    """A regeneration can be routed differently from the plan, so the plan is a fallback for clips
    that have not reported yet — never an override of an attempt that has."""
    job = seed.job(approved.actor, approved.project_id)
    job.clips[0].duration_s = 8
    job.clips[0].resolution = "768P"
    container.jobs.put(job)

    clips = client.get(f"/api/v1/jobs/{job.id}", headers=approved.actor.headers).json()["clips"]

    assert (clips[0]["duration_s"], clips[0]["resolution"]) == (8, "768p")
    assert (clips[1]["duration_s"], clips[1]["resolution"]) == (5, "2k")
