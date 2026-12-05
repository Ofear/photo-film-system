"""`openapi.yaml`: getCredits, getLedger."""

from __future__ import annotations

from fastapi.testclient import TestClient

from pfs_api.container import Container
from pfs_api.identity import Role

from .conftest import Actor, Seeder


def test_credits_reports_both_balances_and_the_subscription(
    client: TestClient, container: Container, seed: Seeder, acme: Actor
) -> None:
    """Two balances, deliberately: authorisation uses `available`, because using `settled` lets two
    concurrent jobs both pass the check and oversell."""
    seed.subscribe(acme, "studio")
    container.credits.reserve(acme.scope, credits=200, job_id="job_1", segment_id="seg0")

    body = client.get("/api/v1/credits", headers=acme.headers).json()

    assert body["settled"] == 1200
    assert body["available"] == 1000
    assert body["open_reservations"] == 200
    assert body["subscription"]["plan"] == "studio"
    assert body["subscription"]["active"] is True
    assert body["subscription"]["monthly_allowance"] == 1200
    assert body["subscription"]["renews_at"].endswith("Z")


def test_credits_with_no_subscription_is_an_empty_account(
    client: TestClient, acme: Actor
) -> None:
    body = client.get("/api/v1/credits", headers=acme.headers).json()
    assert (body["settled"], body["available"], body["open_reservations"]) == (0, 0, 0)
    assert "subscription" not in body


def test_credits_shows_a_cancelled_subscription_as_inactive(
    client: TestClient, container: Container, seed: Seeder, acme: Actor
) -> None:
    seed.subscribe(acme, "studio")
    container.credits.cancel_subscription(acme.scope)
    body = client.get("/api/v1/credits", headers=acme.headers).json()
    assert body["subscription"]["active"] is False
    assert body["settled"] == 1200  # the credits are still there; the entitlement is not


def test_credits_sweeps_an_expired_reservation_before_answering(
    client: TestClient, container: Container, seed: Seeder, acme: Actor, clock
) -> None:
    """A crashed worker must not make a tenant look poorer than they are on the billing screen."""
    seed.subscribe(acme, "studio")
    container.credits.reserve(
        acme.scope, credits=900, job_id="job_crashed", segment_id="seg0", ttl_s=300
    )
    assert client.get("/api/v1/credits", headers=acme.headers).json()["available"] == 300

    clock.advance(301)

    body = client.get("/api/v1/credits", headers=acme.headers).json()
    assert (body["available"], body["open_reservations"]) == (1200, 0)


def test_the_ledger_is_newest_first_and_carries_the_contract_fields(
    client: TestClient, container: Container, seed: Seeder, acme: Actor
) -> None:
    seed.subscribe(acme, "starter")
    container.credits.consume(
        acme.scope, credits=9, generation_id="gen_1", note="qc rejected: dissolve"
    )

    body = client.get("/api/v1/credits/ledger", headers=acme.headers).json()

    assert [r["kind"] for r in body] == ["consume", "subscription_topup"]
    assert set(body[0]) == {
        "id",
        "ts",
        "delta_credits",
        "kind",
        "ref_type",
        "ref_id",
        "balance_after",
        "note",
    }
    assert body[0]["delta_credits"] == -9
    assert body[0]["balance_after"] == 291
    assert body[0]["ref_type"] == "generation"


def test_the_ledger_records_a_zero_credit_row_for_an_unbilled_attempt(
    client: TestClient, container: Container, seed: Seeder, acme: Actor
) -> None:
    """`docs/06 §5.3`. Attempt counts and pass rates have to stay measurable even when nothing was
    charged, or quote accuracy rots invisibly."""
    seed.subscribe(acme, "starter")
    container.credits.record_unbilled_generation(
        acme.scope, generation_id="gen_2", failure_kind="api_error"
    )

    row = client.get("/api/v1/credits/ledger", headers=acme.headers).json()[0]

    assert (row["kind"], row["delta_credits"]) == ("consume", 0)
    assert row["note"] == "unbilled: api_error"


def test_the_ledger_respects_the_limit(
    client: TestClient, container: Container, seed: Seeder, acme: Actor
) -> None:
    seed.subscribe(acme, "studio")
    for i in range(5):
        container.credits.consume(acme.scope, credits=1, generation_id=f"gen_{i}")
    body = client.get("/api/v1/credits/ledger?limit=2", headers=acme.headers).json()
    assert len(body) == 2


def test_a_limit_outside_the_allowed_range_is_rejected(
    client: TestClient, seed: Seeder, acme: Actor
) -> None:
    seed.subscribe(acme, "studio")
    assert client.get("/api/v1/credits/ledger?limit=0", headers=acme.headers).status_code == 422
    assert client.get("/api/v1/credits/ledger?limit=5000", headers=acme.headers).status_code == 422


def test_the_ledger_shows_reserve_and_release_as_a_traceable_pair(
    client: TestClient, container: Container, seed: Seeder, acme: Actor
) -> None:
    """A dispute is answered from this list, so a reservation's whole life is visible in it."""
    seed.subscribe(acme, "starter")
    reservation = container.credits.reserve(
        acme.scope, credits=100, job_id="job_1", segment_id="seg0"
    )
    container.credits.release(acme.scope, reservation.id)

    body = client.get("/api/v1/credits/ledger", headers=acme.headers).json()

    assert [r["kind"] for r in body] == ["release", "reserve", "subscription_topup"]
    assert body[0]["ref_id"] == body[1]["ref_id"] == reservation.id
    assert body[0]["ref_type"] == "reservation"
    assert [r["balance_after"] for r in body] == [300, 200, 300]


def test_a_goodwill_adjustment_appears_in_the_ledger(
    client: TestClient, container: Container, seed: Seeder, acme: Actor, supporter: Actor
) -> None:
    """The billing engine has no exception for a policy-blocked generation; support has a lever."""
    seed.subscribe(acme, "starter")
    container.credits.goodwill_adjustment(
        acme.scope, 9, actor_role=Role.SUPPORT, note="policy block on gen_7, goodwill"
    )
    row = client.get("/api/v1/credits/ledger", headers=acme.headers).json()[0]
    assert (row["kind"], row["delta_credits"]) == ("adjustment", 9)
    assert row["note"] == "policy block on gen_7, goodwill"


def test_the_ledger_is_tenant_scoped(
    client: TestClient, seed: Seeder, acme: Actor, rival: Actor
) -> None:
    seed.subscribe(acme, "studio")
    assert client.get("/api/v1/credits/ledger", headers=rival.headers).json() == []
    assert client.get("/api/v1/credits", headers=rival.headers).json()["settled"] == 0
