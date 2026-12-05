"""`POST /jobs/{jobId}/clips/{clipId}/escalation` — the free resolution (AC-M2-15).

The whole reason this operation exists is the incentive it removes. Before it, the only way to clear
an escalation was `regenerateClip`, which is charged, so **a user had to spend money to say "this
clip is fine"** — while AC-G-04 requires exactly that judgement to be possible, because `clip_14`
(41% frozen) and `clip_16b` (0.67s of black) are in the reference film on those grounds.

So the assertions that matter here are not the status codes. They are: not one credit moves, no
reservation is taken, the failing measurement survives the acceptance, the actor and their words end
up on the ledger, and the paused job comes back — none of which a 200 on its own would tell you.
"""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from pfs_api.billing.ledger import LedgerKind
from pfs_api.container import Container
from pfs_api.records import ClipRunStatus, JobStatus, PausedReason

from .conftest import Actor, Seeder

ESCALATED_CLIP = "clip02"


def _paused_on_escalation(container: Container, seed: Seeder, actor: Actor):
    """A job parked exactly where the state machine waits: `paused` / `awaiting_input`.

    `seed.job` already escalates `clip02` after three attempts, which is the retry cap being hit —
    the only thing added here is the pause it causes.
    """
    project = seed.project(actor)
    assets = seed.assets(actor, project.id)
    seed.curation(actor, project.id, assets)
    seed.storyboard(actor, project.id)
    job = seed.job(actor, project.id)
    job.status = JobStatus.PAUSED
    job.paused_reason = PausedReason.AWAITING_INPUT
    container.jobs.put(job)
    seed.escalation(actor, job.id, ESCALATED_CLIP)
    return project, job


def _resolve(
    client: TestClient, actor: Actor, job_id: str, clip_id: str, decision: str, why: str = ""
):
    return client.post(
        f"/api/v1/jobs/{job_id}/clips/{clip_id}/escalation",
        json={"decision": decision, "justification": why},
        headers=actor.headers,
    )


@pytest.mark.parametrize("decision", ["accept_as_is", "drop_clip"])
def test_resolving_costs_nothing_and_reserves_nothing(
    decision: str, client: TestClient, container: Container, seed: Seeder, acme: Actor
) -> None:
    """The operation's entire purpose. Both balances stand still and no reservation is opened.

    Asserted on `available` as well as `settled`: a reservation would leave `settled` untouched and
    still make the user unable to spend their own credits, which is the same harm one step removed.
    """
    seed.subscribe(acme, "studio")
    _, job = _paused_on_escalation(container, seed, acme)
    before = container.credits.balances(acme.scope)

    response = _resolve(client, acme, job.id, ESCALATED_CLIP, decision, "a human looked at it")

    assert response.status_code == 200, response.text
    assert response.json()["credits_charged"] == 0
    after = container.credits.balances(acme.scope)
    assert (after.settled, after.available, after.open_reservations) == (
        before.settled,
        before.available,
        0,
    )
    assert container.credits.reservations_for_job(acme.scope, job.id) == []


@pytest.mark.parametrize("decision", ["accept_as_is", "drop_clip"])
def test_resolving_works_on_an_account_that_could_not_pay_for_a_regeneration(
    decision: str, client: TestClient, container: Container, seed: Seeder, acme: Actor
) -> None:
    """No subscription, zero balance — and the escalation still clears.

    This is the free/paid split at its sharpest: the same clip, on the same account, cannot be
    regenerated (402) but can be accepted or dropped. If this test ever needed a subscription, the
    paywall would have moved onto a decision the user should never have to buy.
    """
    _, job = _paused_on_escalation(container, seed, acme)
    assert container.credits.balances(acme.scope).available == 0

    charged = client.post(
        f"/api/v1/jobs/{job.id}/clips/{ESCALATED_CLIP}/regenerate", json={}, headers=acme.headers
    )
    assert charged.status_code == 402

    free = _resolve(client, acme, job.id, ESCALATED_CLIP, decision, "fine as it is")
    assert free.status_code == 200, free.text


def test_accept_as_is_keeps_the_clip_without_rewriting_its_qc_verdict(
    client: TestClient, container: Container, seed: Seeder, acme: Actor
) -> None:
    """The clip was accepted *despite* the verdict. Erasing the measurement would erase why the
    decision was needed at all — and AC-G-04's two clips are only defensible with the numbers
    attached."""
    _, job = _paused_on_escalation(container, seed, acme)

    _resolve(client, acme, job.id, ESCALATED_CLIP, "accept_as_is", "the hold reads as a beat")

    view = client.get(f"/api/v1/jobs/{job.id}", headers=acme.headers).json()
    clip = next(c for c in view["clips"] if c["clip_id"] == ESCALATED_CLIP)
    assert clip["status"] == "accepted"
    assert view["progress"]["clips_escalated"] == 0
    record = next(c for c in container.jobs.get(acme.scope, job.id).clips if c.clip_id == ESCALATED_CLIP)
    assert record.status is ClipRunStatus.ACCEPTED
    assert record.qc_verdict != "pass"  # untouched, whatever QC said


def test_drop_clip_settles_the_beat_rather_than_leaving_it_outstanding(
    client: TestClient, container: Container, seed: Seeder, acme: Actor
) -> None:
    """A dropped beat is neither accepted nor still waiting.

    `openapi.yaml` ClipStatus.status has no `dropped` member and `rejected` is exactly "will not
    appear in the film", so it is reported as rejected — but it must not be counted as accepted
    either: the film is one beat shorter and has to say so.
    """
    _, job = _paused_on_escalation(container, seed, acme)
    accepted_before = client.get(f"/api/v1/jobs/{job.id}", headers=acme.headers).json()["progress"][
        "clips_accepted"
    ]

    _resolve(client, acme, job.id, ESCALATED_CLIP, "drop_clip", "the film works without it")

    view = client.get(f"/api/v1/jobs/{job.id}", headers=acme.headers).json()
    clip = next(c for c in view["clips"] if c["clip_id"] == ESCALATED_CLIP)
    assert clip["status"] == "rejected"
    assert view["progress"]["clips_escalated"] == 0
    assert view["progress"]["clips_accepted"] == accepted_before


def test_the_judgement_lands_on_the_ledger_with_the_actor_and_their_words(
    client: TestClient, container: Container, seed: Seeder, acme: Actor
) -> None:
    """A human overruling the QC engine has to be attributable later — the same reason a Gate A
    policy override is recorded with its actor. Zero credits, and an `adjustment` rather than a
    `consume`: nothing was generated, and a zero-credit `consume` would inflate the attempt counts
    that quote accuracy is measured from."""
    _, job = _paused_on_escalation(container, seed, acme)

    body = _resolve(
        client, acme, job.id, ESCALATED_CLIP, "accept_as_is", "the hold reads as a deliberate beat"
    ).json()

    rows = container.credits.ledger_rows(acme.scope)
    row = next(r for r in rows if r.id == body["ledger_row_id"])
    assert row.delta_credits == 0
    assert row.kind is LedgerKind.ADJUSTMENT
    assert row.job_id == job.id
    assert "accept_as_is" in row.note
    assert "deliberate beat" in row.note
    assert row.meta["actor"] == acme.user_id
    assert row.meta["clip_id"] == ESCALATED_CLIP
    assert row.meta["billable"] is False

    resolution = container.escalation_resolutions.for_clip(acme.scope, job.id, ESCALATED_CLIP)
    assert resolution is not None
    assert (resolution.actor, resolution.justification) == (
        acme.user_id,
        "the hold reads as a deliberate beat",
    )
    assert resolution.ledger_row_id == row.id


def test_the_job_un_pauses_because_this_is_the_decision_it_was_waiting_on(
    client: TestClient, container: Container, seed: Seeder, acme: Actor
) -> None:
    """Before this endpoint a paused job could only be un-paused by spending money or cancelling the
    whole film."""
    _, job = _paused_on_escalation(container, seed, acme)
    assert client.get(f"/api/v1/jobs/{job.id}", headers=acme.headers).json()["paused_reason"] == (
        "awaiting_input"
    )

    _resolve(client, acme, job.id, ESCALATED_CLIP, "accept_as_is", "fine")

    view = client.get(f"/api/v1/jobs/{job.id}", headers=acme.headers).json()
    assert view["status"] == "generating"
    assert "paused_reason" not in view
    # And the section that owns the state machine is told, rather than left to notice.
    assert [
        (r.clip_id, r.decision.value) for r in container.launcher.resolutions  # type: ignore[attr-defined]
    ] == [(ESCALATED_CLIP, "accept_as_is")]


def test_the_job_stays_paused_while_another_clip_is_still_escalated(
    client: TestClient, container: Container, seed: Seeder, acme: Actor
) -> None:
    """One answer does not settle two questions. Resuming with work outstanding would hand the job
    back to the orchestrator with a decision it still cannot make."""
    _, job = _paused_on_escalation(container, seed, acme)
    record = container.jobs.get(acme.scope, job.id)
    other = next(c for c in record.clips if c.clip_id == "clip01")
    other.status = ClipRunStatus.ESCALATED
    container.jobs.put(record)
    seed.escalation(acme, job.id, "clip01")

    _resolve(client, acme, job.id, ESCALATED_CLIP, "drop_clip", "not this one")

    view = client.get(f"/api/v1/jobs/{job.id}", headers=acme.headers).json()
    assert (view["status"], view["paused_reason"]) == ("paused", "awaiting_input")


def test_a_pause_for_balance_is_not_this_endpoints_to_clear(
    client: TestClient, container: Container, seed: Seeder, acme: Actor
) -> None:
    """A job paused because the money ran out does not resume because a clip was accepted — the
    reason it stopped is still true."""
    _, job = _paused_on_escalation(container, seed, acme)
    record = container.jobs.get(acme.scope, job.id)
    record.paused_reason = PausedReason.BALANCE
    container.jobs.put(record)

    _resolve(client, acme, job.id, ESCALATED_CLIP, "accept_as_is", "fine")

    view = client.get(f"/api/v1/jobs/{job.id}", headers=acme.headers).json()
    assert (view["status"], view["paused_reason"]) == ("paused", "balance")


def test_a_resolved_escalation_leaves_the_outstanding_queue(
    client: TestClient, container: Container, seed: Seeder, acme: Actor
) -> None:
    """`listEscalations` is the queue of decisions still needed. Leaving a resolved one in would make
    the film look unfinishable and invite a second, contradictory judgement."""
    _, job = _paused_on_escalation(container, seed, acme)
    assert len(client.get(f"/api/v1/jobs/{job.id}/escalations", headers=acme.headers).json()) == 1

    _resolve(client, acme, job.id, ESCALATED_CLIP, "accept_as_is", "fine")

    assert client.get(f"/api/v1/jobs/{job.id}/escalations", headers=acme.headers).json() == []


def test_resolving_a_clip_that_is_not_escalated_is_a_409_not_a_silent_success(
    client: TestClient, container: Container, seed: Seeder, acme: Actor
) -> None:
    """Resolving something that needs no resolution must not tell the client a decision landed."""
    _, job = _paused_on_escalation(container, seed, acme)

    response = _resolve(client, acme, job.id, "clip00", "accept_as_is", "already fine")

    assert response.status_code == 409, response.text
    assert container.escalation_resolutions.for_clip(acme.scope, job.id, "clip00") is None
    assert container.credits.ledger_rows(acme.scope) == []


def test_resolving_the_same_clip_twice_is_a_409(
    client: TestClient, container: Container, seed: Seeder, acme: Actor
) -> None:
    """The first judgement is the one on the record. A second decision would leave two different
    justifications for the same clip and no way to tell which one shipped it."""
    _, job = _paused_on_escalation(container, seed, acme)
    assert _resolve(client, acme, job.id, ESCALATED_CLIP, "accept_as_is", "fine").status_code == 200

    second = _resolve(client, acme, job.id, ESCALATED_CLIP, "drop_clip", "changed my mind")

    assert second.status_code == 409, second.text
    resolution = container.escalation_resolutions.for_clip(acme.scope, job.id, ESCALATED_CLIP)
    assert resolution is not None
    assert resolution.justification == "fine"


def test_an_unknown_decision_is_a_422_carrying_the_legal_values(
    client: TestClient, container: Container, seed: Seeder, acme: Actor
) -> None:
    """And in the contract's own `violations` shape, not FastAPI's `detail` — `openapi.yaml` types
    this 422 as `components.responses.ValidationError`."""
    _, job = _paused_on_escalation(container, seed, acme)

    response = _resolve(client, acme, job.id, ESCALATED_CLIP, "ship_it", "why not")

    assert response.status_code == 422, response.text
    violation = response.json()["violations"][0]
    assert violation["rule_id"] == "escalation.decision"
    assert "accept_as_is" in violation["message"] and "drop_clip" in violation["message"]
    assert container.escalation_resolutions.for_job(acme.scope, job.id) == []


def test_an_unknown_decision_is_refused_before_anything_is_recorded(
    client: TestClient, container: Container, seed: Seeder, acme: Actor
) -> None:
    """A 422 must be free of side effects, the same rule a 402 is held to."""
    _, job = _paused_on_escalation(container, seed, acme)

    _resolve(client, acme, job.id, ESCALATED_CLIP, "", "")

    assert container.credits.ledger_rows(acme.scope) == []
    record = next(
        c for c in container.jobs.get(acme.scope, job.id).clips if c.clip_id == ESCALATED_CLIP
    )
    assert record.status is ClipRunStatus.ESCALATED


def test_a_justification_is_optional_but_the_actor_never_is(
    client: TestClient, container: Container, seed: Seeder, acme: Actor
) -> None:
    """`openapi.yaml` does not require `justification`, so neither does this. Who decided is not
    optional — it is the whole value of the record."""
    _, job = _paused_on_escalation(container, seed, acme)

    response = client.post(
        f"/api/v1/jobs/{job.id}/clips/{ESCALATED_CLIP}/escalation",
        json={"decision": "accept_as_is"},
        headers=acme.headers,
    )

    assert response.status_code == 200, response.text
    resolution = container.escalation_resolutions.for_clip(acme.scope, job.id, ESCALATED_CLIP)
    assert resolution is not None
    assert (resolution.justification, resolution.actor) == ("", acme.user_id)


def test_another_tenant_cannot_resolve_this_tenants_escalation(
    client: TestClient, container: Container, seed: Seeder, acme: Actor, rival: Actor
) -> None:
    """Isolation asserted, not assumed — a 404, because the job is not the rival's to see."""
    _, job = _paused_on_escalation(container, seed, acme)

    response = _resolve(client, rival, job.id, ESCALATED_CLIP, "accept_as_is", "mine now")

    assert response.status_code == 404
    assert container.escalation_resolutions.for_job(acme.scope, job.id) == []


def test_an_unknown_clip_is_a_404(
    client: TestClient, container: Container, seed: Seeder, acme: Actor
) -> None:
    """Distinct from the 409: "there is no such clip" and "that clip has nothing to resolve" are
    different answers, and only the second one means the client asked a sensible question."""
    _, job = _paused_on_escalation(container, seed, acme)

    assert _resolve(client, acme, job.id, "clip99", "accept_as_is").status_code == 404
