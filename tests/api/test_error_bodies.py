"""One error shape, everywhere except the 402 that declares its own.

`openapi.yaml` types every error response it declares as `components.responses.ValidationError` — a
body of `violations`. Four paths did not honour that, and were found by pointing the web app at the
real API for the first time (`docs/ccr/api-error-bodies-and-a-silently-dropped-join-choice.md` §1).
Measured before the fix, on `create_app()`:

    GET  /api/v1/projects           no header    401 {"detail": "missing bearer token"}
    GET  .../prj_nope/storyboard                 404 {"detail": "project 'prj_nope' not found"}
    PUT  .../storyboard      after Gate B        409 {"detail": "Gate B was already approved …"}
    POST /api/v1/projects    bad field type      422 {"detail": [{"type": "int_parsing", …}]}

Every assertion below is on the envelope, and every one of them fails against those bodies. The
cost of getting this wrong is not cosmetic: a real 401 showed the user *"getCuration failed: HTTP
401"* while the server had said *"missing bearer token"* — a client looking for `violations` finds
nothing and synthesises something worse than the sentence it was given.

So the other half of this file is about the sentences. They were the good part and they are checked
verbatim, because an envelope change that quietly rewrote the 409 into "Conflict" would pass a
shape test and lose the thing worth keeping.
"""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from pfs_api.container import Container
from pfs_api.records import GateApproval, ProjectStatus

from .conftest import CEILING_AT_2, Actor, Ready, Seeder

#: `components.schemas.Violation`'s properties, minus the optional `clip_id` that only Gate B
#: findings carry. Every error body in this section must be renderable by a client that knows only
#: this — which is the whole point of having one shape.
VIOLATION_KEYS = {"rule_id", "severity", "message", "suggested_repair", "overridden"}

#: `components.schemas.Violation.severity`'s enum. An error the API *returns* is always blocking:
#: the request did not happen. `degrading` and `cosmetic` describe findings about a film.
SEVERITIES = {"blocking", "degrading", "cosmetic"}


def only_violation(response: object) -> dict[str, object]:
    """The single violation in an error body, with the body's shape asserted on the way through."""
    body = response.json()  # type: ignore[attr-defined]
    assert "detail" not in body, f"body still carries FastAPI's `detail`: {body}"
    assert "violations" in body, f"body has no `violations`: {body}"
    [violation] = body["violations"]
    assert set(violation) == VIOLATION_KEYS
    assert violation["severity"] in SEVERITIES
    return violation  # type: ignore[no-any-return]


# --------------------------------------------------------------------------- #
# The four measured paths
# --------------------------------------------------------------------------- #


def test_a_missing_bearer_token_is_a_violation_and_keeps_its_sentence(
    client: TestClient,
) -> None:
    """The 401 that started this: the server's explanation must reach the client.

    `missing bearer token` is the difference between a user who knows to sign in and a user staring
    at "HTTP 401".
    """
    response = client.get("/api/v1/projects")

    assert response.status_code == 401
    violation = only_violation(response)
    assert violation["rule_id"] == "unauthorized"
    assert violation["message"] == "missing bearer token"


def test_an_unknown_token_is_the_same_shape(client: TestClient, acme: Actor) -> None:
    """A revoked or invented token, distinguished from an absent one only by the sentence."""
    response = client.get("/api/v1/projects", headers={"Authorization": "Bearer nope"})

    assert response.status_code == 401
    violation = only_violation(response)
    assert violation["rule_id"] == "unauthorized"
    assert violation["message"] == "unknown or revoked bearer token"


def test_a_missing_project_is_a_violation_that_names_it(
    client: TestClient, acme: Actor
) -> None:
    response = client.get("/api/v1/projects/prj_nope/storyboard", headers=acme.headers)

    assert response.status_code == 404
    violation = only_violation(response)
    assert violation["rule_id"] == "not_found"
    assert violation["message"] == "project 'prj_nope' not found"


def test_editing_after_gate_b_keeps_the_sentence_worth_keeping(
    client: TestClient, container: Container, seed: Seeder, ready: Ready
) -> None:
    """The 409 the CCR called better than the mock's, checked word for word.

    It tells the user the way out *and* that the way out is free — "Reject Gate B first (which costs
    nothing) and then edit". A generic "Conflict" would be a strictly worse product, so the test
    asserts the clause rather than the status.
    """
    approval = GateApproval(
        id=container.ids.next("gtb"),
        tenant_id=ready.actor.tenant_id,
        project_id=ready.project_id,
        gate="b",
        approved=True,
        actor=ready.actor.user_id,
        at=container.clock.now(),
        retry_budget_per_clip=2,
        accept_ceiling_credits=CEILING_AT_2,
    )
    container.gates.put(approval)

    response = client.put(
        f"/api/v1/projects/{ready.project_id}/storyboard", json={}, headers=ready.actor.headers
    )

    assert response.status_code == 409
    violation = only_violation(response)
    assert violation["rule_id"] == "conflict"
    assert "Reject Gate B first (which costs nothing) and then edit." in violation["message"]
    assert str(CEILING_AT_2) in violation["message"]


def test_a_body_pydantic_rejects_is_one_violation_per_field(
    client: TestClient, acme: Actor
) -> None:
    """Framework-level 422s — the general case the two route-level workarounds were dodging.

    One violation per rejected field, each naming the field in the dotted form a client can show,
    because "Input should be a valid integer" without a field name is unactionable. And nothing but
    `loc` and `msg` is read: a pydantic error's `input` and `ctx` can hold values that are not
    JSON-serialisable, which turns a 422 into a 500.
    """
    response = client.post(
        "/api/v1/projects",
        json={
            "name": "Rosh Hashanah 2026",
            "rights_attested": True,
            "target_runtime_s": "not-an-int",
            "policy_pack_id": [],
        },
        headers=acme.headers,
    )

    assert response.status_code == 422
    body = response.json()
    assert "detail" not in body, f"body still carries pydantic's `detail`: {body}"
    assert len(body["violations"]) == 2

    for violation in body["violations"]:
        assert set(violation) == VIOLATION_KEYS
        assert violation["rule_id"] == "contract"
        assert violation["severity"] == "blocking"

    messages = sorted(v["message"] for v in body["violations"])
    assert messages == [
        "body.policy_pack_id: Input should be a valid string",
        "body.target_runtime_s: Input should be a valid integer, "
        "unable to parse string as an integer",
    ]


# --------------------------------------------------------------------------- #
# Errors the framework raises on its own
# --------------------------------------------------------------------------- #


def test_a_path_that_does_not_exist_is_the_same_shape(client: TestClient) -> None:
    """Starlette's own 404, wrapped. A client should not need a second parser for a typo in a URL."""
    response = client.get("/api/v1/no-such-thing")

    assert response.status_code == 404
    violation = only_violation(response)
    assert violation["rule_id"] == "not_found"


def test_a_method_the_route_lacks_keeps_its_allow_header(client: TestClient) -> None:
    """The 405 a CORS preflight gets today, and the header a client acts on.

    `Allow` is the useful part of a 405, and replacing Starlette's handler is exactly how it gets
    dropped — so the envelope is asserted alongside the header, not instead of it. (That this is a
    405 at all is the CORS item; it is a separate change and this test does not assume it.)
    """
    response = client.options("/api/v1/projects")

    assert response.status_code == 405
    assert response.headers["allow"] == "POST"
    violation = only_violation(response)
    assert violation["rule_id"] == "method_not_allowed"
    assert violation["message"] == "Method Not Allowed"


# --------------------------------------------------------------------------- #
# The one declared exception
# --------------------------------------------------------------------------- #


def test_a_402_keeps_its_own_documented_shape(
    client: TestClient, seed: Seeder, ready: Ready
) -> None:
    """402 is **not** wrapped, and that is the contract, not an oversight.

    `components.responses.PaymentRequired` is its own schema because the UI has to offer the exact
    top-up. Folding it into `violations` would turn the shortfall into prose, and a 402 without a
    number is a dead end for the user (`docs/06 §5.2`).
    """
    response = client.post(
        f"/api/v1/projects/{ready.project_id}/storyboard",
        json={"retry_budget_per_clip": 2},
        headers=ready.actor.headers,
    )

    assert response.status_code == 402, response.text
    body = response.json()
    assert "violations" not in body
    assert body["reason"] == "no_subscription"
    assert body["shortfall_credits"] == CEILING_AT_2
    assert body["required_credits"] == CEILING_AT_2


# --------------------------------------------------------------------------- #
# The two hand-written validations, which the general handler does not replace
# --------------------------------------------------------------------------- #


def test_an_omitted_device_id_still_gets_its_hand_written_sentence(
    client: TestClient, ready: Ready
) -> None:
    """`JoinChoiceBody.device_id` stays defaulted, and this is why.

    With the general 422 handler in place the workaround is *removable* — but pydantic would say
    "Field required", where the route says a cut is not the absence of a device and names both legal
    answers. Omitting the field is precisely the mistake a client makes when it believes those are
    the same thing, so the sentence is load-bearing rather than decorative.
    """
    response = client.put(
        f"/api/v1/projects/{ready.project_id}/storyboard",
        json={"join_choices": [{"from_photo": "a", "to_photo": "b"}]},
        headers=ready.actor.headers,
    )

    assert response.status_code == 422, response.text
    violation = only_violation(response)
    assert violation["rule_id"] == "gate_b.join_choice_device_required"
    assert "null means a deliberate hard cut and is not the same as saying nothing" in (
        violation["message"]
    )
    assert violation["suggested_repair"] == (
        'send "device_id": null for a hard cut, or a device_id from devices[]'
    )


def test_an_unknown_escalation_decision_still_names_both_legal_values(
    client: TestClient, seed: Seeder, acme: Actor
) -> None:
    """Same for `ResolveEscalationRequest.decision`: pydantic would list the values, the route says
    what each one does, and two values are the whole vocabulary of the endpoint."""
    project = seed.project(acme, status=ProjectStatus.GENERATING)
    job = seed.job(acme, project.id)
    seed.escalation(acme, job.id)

    response = client.post(
        f"/api/v1/jobs/{job.id}/clips/clip02/escalation",
        json={"decision": "delete_it"},
        headers=acme.headers,
    )

    assert response.status_code == 422, response.text
    violation = only_violation(response)
    assert violation["rule_id"] == "escalation.decision"
    assert "'delete_it' is not a resolution" in violation["message"]
    assert "accept_as_is" in violation["suggested_repair"]
    assert "drop_clip" in violation["suggested_repair"]


# --------------------------------------------------------------------------- #
# The sweep: nothing anywhere returns the other shape
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize(
    ("method", "path", "body", "status"),
    [
        ("GET", "/api/v1/projects", None, 401),
        ("GET", "/api/v1/credits", None, 401),
        ("GET", "/api/v1/projects/prj_nope/curation", None, 404),
        ("GET", "/api/v1/projects/prj_nope/storyboard", None, 404),
        ("GET", "/api/v1/jobs/job_nope", None, 404),
        ("GET", "/api/v1/jobs/job_nope/escalations", None, 404),
        ("GET", "/api/v1/jobs/job_nope/renders", None, 404),
        ("POST", "/api/v1/projects/prj_nope/curation", {}, 404),
        ("POST", "/api/v1/jobs", {"project_id": "prj_nope"}, 404),
        ("POST", "/api/v1/projects", {"name": "x", "rights_attested": False}, 422),
        ("POST", "/api/v1/projects", {"rights_attested": True}, 422),
        ("GET", "/api/v1/no-such-thing", None, 404),
    ],
)
def test_no_error_path_returns_the_undocumented_shape(
    client: TestClient,
    acme: Actor,
    method: str,
    path: str,
    body: dict[str, object] | None,
    status: int,
) -> None:
    """Twelve error paths across all four routers, including the two that need no token.

    A sweep rather than a spot check, because the defect was not one route getting it wrong — it was
    a body shape nobody had a single place to enforce. A new route that raises `HTTPException`
    directly, or a new request model that lets pydantic reject, lands here.
    """
    headers = {} if status == 401 else acme.headers
    response = client.request(method, path, json=body, headers=headers)

    assert response.status_code == status, response.text
    payload = response.json()
    assert "detail" not in payload, f"{method} {path} returned `detail`: {payload}"
    assert payload["violations"], f"{method} {path} returned an empty violations list"
    for violation in payload["violations"]:
        assert set(violation) == VIOLATION_KEYS
        assert violation["rule_id"], "a violation with no rule_id cannot be branched on"
        assert violation["message"], "a violation with no message cannot be shown to anyone"
        assert violation["severity"] in SEVERITIES
