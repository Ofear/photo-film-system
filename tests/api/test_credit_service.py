"""The credit service: reserve, release, consume, refund, expiry, subscriptions, goodwill.

The billing rules under test are decided in `docs/06 §5` and are not relitigated here. What is
tested is that the code actually implements them — particularly the two that are easy to
accidentally soften: `consume` cannot fail, and unbilled attempts still get a row.
"""

from __future__ import annotations

import pytest

from pfs_api.billing import ABSORBED_STALL_NOTE, LedgerKind, ReservationStatus
from pfs_api.billing.ledger import reserved_total, settled_balance
from pfs_api.clock import FixedClock
from pfs_api.container import Container
from pfs_api.errors import Conflict, NotFound, PaymentRequired
from pfs_api.identity import Role

from .conftest import Actor


def test_subscribing_grants_the_monthly_allowance_through_the_ledger(
    container: Container, acme: Actor
) -> None:
    """There is no other way credits enter an account — no stored balance to bump."""
    container.credits.subscribe(acme.scope, "starter")
    balances = container.credits.balances(acme.scope)
    assert balances.settled == 300
    assert balances.available == 300
    kinds = [r.kind for r in container.credits.ledger_rows(acme.scope)]
    assert kinds == [LedgerKind.SUBSCRIPTION_TOPUP]


def test_subscribing_to_an_unknown_plan_is_a_404(container: Container, acme: Actor) -> None:
    with pytest.raises(NotFound):
        container.credits.subscribe(acme.scope, "platinum-unicorn")


def test_renewal_tops_up_and_moves_the_period(
    container: Container, acme: Actor, clock: FixedClock
) -> None:
    container.credits.subscribe(acme.scope, "starter")
    clock.advance(31 * 24 * 3600)
    sub = container.credits.renew(acme.scope)
    assert container.credits.balances(acme.scope).settled == 600
    assert sub.renews_at is not None and sub.renews_at > clock.now()


def test_a_lapsed_period_reads_as_inactive_even_while_status_says_active(
    container: Container, acme: Actor, clock: FixedClock
) -> None:
    """Otherwise a failed billing webhook silently becomes free generation."""
    container.credits.subscribe(acme.scope, "starter")
    assert container.credits.has_active_subscription(acme.scope)
    clock.advance(31 * 24 * 3600)
    assert not container.credits.has_active_subscription(acme.scope)


def test_cancelling_a_subscription_blocks_generation_while_credits_remain(
    container: Container, acme: Actor
) -> None:
    """Both conditions are required: a healthy balance is not an entitlement (`docs/06 §5.0`)."""
    container.credits.subscribe(acme.scope, "studio")
    container.credits.cancel_subscription(acme.scope)
    with pytest.raises(PaymentRequired) as excinfo:
        container.credits.authorize(acme.scope, 10)
    assert excinfo.value.reason == "no_subscription"
    assert excinfo.value.available_credits == 1200


def test_renewing_without_a_subscription_is_a_404(container: Container, acme: Actor) -> None:
    with pytest.raises(NotFound):
        container.credits.renew(acme.scope)


def test_cancelling_without_a_subscription_is_a_404(container: Container, acme: Actor) -> None:
    with pytest.raises(NotFound):
        container.credits.cancel_subscription(acme.scope)


def test_grant_must_be_positive(container: Container, acme: Actor) -> None:
    with pytest.raises(ValueError, match="must be positive"):
        container.credits.grant(acme.scope, -5)


def test_expiring_credits_reduces_settled(container: Container, acme: Actor) -> None:
    container.credits.grant(acme.scope, 100, note="promo")
    container.credits.expire_credits(acme.scope, 40, note="promo lapsed")
    assert container.credits.balances(acme.scope).settled == 60


def test_expiring_a_non_positive_amount_is_rejected(container: Container, acme: Actor) -> None:
    with pytest.raises(ValueError, match="must be positive"):
        container.credits.expire_credits(acme.scope, 0)


def test_reserve_reduces_available_but_not_settled(container: Container, acme: Actor) -> None:
    """This is the anti-oversell mechanism in one assertion."""
    container.credits.subscribe(acme.scope, "starter")
    container.credits.reserve(acme.scope, credits=120, job_id="job_1", segment_id="seg0")
    balances = container.credits.balances(acme.scope)
    assert (balances.settled, balances.available, balances.open_reservations) == (300, 180, 120)


def test_reserving_more_than_available_is_a_402_with_the_shortfall(
    container: Container, acme: Actor
) -> None:
    container.credits.subscribe(acme.scope, "starter")
    with pytest.raises(PaymentRequired) as excinfo:
        container.credits.reserve(acme.scope, credits=500, job_id="job_1", segment_id="seg0")
    assert excinfo.value.shortfall_credits == 200
    assert excinfo.value.payload["reason"] == "insufficient_credits"


def test_a_reservation_must_be_positive(container: Container, acme: Actor) -> None:
    container.credits.subscribe(acme.scope, "starter")
    with pytest.raises(ValueError, match="must be positive"):
        container.credits.reserve(acme.scope, credits=0, job_id="job_1", segment_id="seg0")


def test_consuming_against_a_reservation_moves_settled_and_leaves_available_flat(
    container: Container, acme: Actor
) -> None:
    """A charge inside its reservation must not deduct twice.

    Reserve 120 (available 180), consume 30 of it: settled falls to 270 and the reservation shrinks
    to 90, so available stays 180. If available moved, a job would be starved by its own spending.
    """
    container.credits.subscribe(acme.scope, "starter")
    reservation = container.credits.reserve(
        acme.scope, credits=120, job_id="job_1", segment_id="seg0"
    )
    container.credits.consume(
        acme.scope, credits=30, generation_id="gen_1", reservation_id=reservation.id
    )
    balances = container.credits.balances(acme.scope)
    assert (balances.settled, balances.available, balances.open_reservations) == (270, 180, 90)


def test_releasing_returns_only_the_unused_remainder(container: Container, acme: Actor) -> None:
    container.credits.subscribe(acme.scope, "starter")
    reservation = container.credits.reserve(
        acme.scope, credits=120, job_id="job_1", segment_id="seg0"
    )
    container.credits.consume(
        acme.scope, credits=30, generation_id="gen_1", reservation_id=reservation.id
    )
    container.credits.release(acme.scope, reservation.id)
    balances = container.credits.balances(acme.scope)
    assert (balances.settled, balances.available, balances.open_reservations) == (270, 270, 0)
    assert reservation.status is ReservationStatus.CONSUMED


def test_release_is_idempotent(container: Container, acme: Actor) -> None:
    """The orchestrator retries steps. A release that double-credited would mint free credits."""
    container.credits.subscribe(acme.scope, "starter")
    reservation = container.credits.reserve(
        acme.scope, credits=100, job_id="job_1", segment_id="seg0"
    )
    container.credits.release(acme.scope, reservation.id)
    container.credits.release(acme.scope, reservation.id)
    container.credits.release(acme.scope, reservation.id)
    assert container.credits.balances(acme.scope).available == 300
    assert reservation.status is ReservationStatus.RELEASED


def test_releasing_an_unknown_reservation_is_a_404(container: Container, acme: Actor) -> None:
    with pytest.raises(NotFound):
        container.credits.release(acme.scope, "res_nope")


def test_release_job_frees_every_open_reservation_for_that_job(
    container: Container, acme: Actor
) -> None:
    container.credits.subscribe(acme.scope, "studio")
    container.credits.reserve(acme.scope, credits=100, job_id="job_1", segment_id="seg0")
    container.credits.reserve(acme.scope, credits=50, job_id="job_1", segment_id="seg1")
    container.credits.reserve(acme.scope, credits=25, job_id="job_2", segment_id="seg0")
    released = container.credits.release_job(acme.scope, "job_1")
    assert released == 150
    assert container.credits.balances(acme.scope).open_reservations == 25


def test_consume_never_fails_even_with_no_balance_at_all(
    container: Container, acme: Actor
) -> None:
    """Full pass-through: the vendor already charged us.

    Refusing to record it would not un-bill us, it would only hide the loss. The protection is the
    cap approved at Gate B, not a refusal after the money is gone (`docs/06 §5.2`).
    """
    container.credits.consume(acme.scope, credits=40, generation_id="gen_1")
    assert container.credits.balances(acme.scope).settled == -40


def test_a_qc_rejected_attempt_is_charged(container: Container, acme: Actor) -> None:
    """The user is buying the risk: a video was produced (`docs/06 §5.2`, row 2)."""
    container.credits.subscribe(acme.scope, "starter")
    container.credits.consume(
        acme.scope, credits=9, generation_id="gen_1", note="qc rejected: dissolve"
    )
    assert container.credits.balances(acme.scope).settled == 291


def test_consume_rejects_a_negative_amount(container: Container, acme: Actor) -> None:
    with pytest.raises(ValueError, match="use refund"):
        container.credits.consume(acme.scope, credits=-5, generation_id="gen_1")


def test_consuming_against_an_unknown_reservation_is_a_404(
    container: Container, acme: Actor
) -> None:
    with pytest.raises(NotFound):
        container.credits.consume(
            acme.scope, credits=5, generation_id="gen_1", reservation_id="res_nope"
        )


def test_an_unbilled_attempt_still_writes_a_zero_credit_row(
    container: Container, acme: Actor
) -> None:
    """`docs/06 §5.3`. If unbilled attempts are invisible, first-attempt pass rate is wrong and
    quote accuracy (AC-M2-04) rots without anyone seeing it."""
    container.credits.subscribe(acme.scope, "starter")
    row = container.credits.record_unbilled_generation(
        acme.scope, generation_id="gen_1", failure_kind="api_error"
    )
    assert row.delta_credits == 0
    assert row.kind is LedgerKind.CONSUME
    assert row.meta == {"billable": False, "failure_kind": "api_error"}
    assert container.credits.balances(acme.scope).settled == 300


def test_a_402_from_the_vendor_charges_nothing(container: Container, acme: Actor) -> None:
    """Verified in the reference project: nothing is charged on 402, hit three times."""
    container.credits.subscribe(acme.scope, "starter")
    container.credits.record_unbilled_generation(
        acme.scope, generation_id="gen_1", failure_kind="balance"
    )
    assert container.credits.balances(acme.scope).settled == 300


def test_refund_must_be_positive(container: Container, acme: Actor) -> None:
    with pytest.raises(ValueError, match="must be positive"):
        container.credits.refund(acme.scope, credits=0, generation_id="gen_1", note="x")


def test_the_stall_race_duplicate_is_the_one_absorbed_cost(
    container: Container, acme: Actor
) -> None:
    """A `running` MiniMax task cannot be cancelled, so racing a resubmit can pay twice for one
    clip. The user did not choose that and cannot avoid it, so we eat it — as a `refund` row with a
    fixed note, keeping the billing rule itself exception-free (`docs/06 §5.2`)."""
    container.credits.subscribe(acme.scope, "starter")
    container.credits.consume(acme.scope, credits=9, generation_id="gen_1a")
    container.credits.consume(acme.scope, credits=9, generation_id="gen_1b")
    container.credits.absorb_stall_duplicate(acme.scope, credits=9, generation_id="gen_1b")
    rows = container.credits.ledger_rows(acme.scope)
    assert rows[0].kind is LedgerKind.REFUND
    assert rows[0].note == ABSORBED_STALL_NOTE
    assert container.credits.balances(acme.scope).settled == 291


def test_goodwill_adjustment_requires_the_support_role(
    container: Container, acme: Actor, supporter: Actor
) -> None:
    """A policy-blocked generation is charged — the rule has no exception — so the pressure goes
    here, to a human decision recorded as an `adjustment` row (`docs/06 §5.2`, support note)."""
    with pytest.raises(Conflict):
        container.credits.goodwill_adjustment(
            acme.scope, 20, actor_role=Role.OWNER, note="policy block"
        )
    row = container.credits.goodwill_adjustment(
        acme.scope, 20, actor_role=Role.SUPPORT, note="policy block on gen_7, goodwill"
    )
    assert row.kind is LedgerKind.ADJUSTMENT
    assert container.credits.balances(acme.scope).settled == 20


def test_a_goodwill_adjustment_must_carry_a_reason(
    container: Container, acme: Actor, supporter: Actor
) -> None:
    with pytest.raises(ValueError, match="must carry a reason"):
        container.credits.goodwill_adjustment(acme.scope, 20, actor_role=Role.SUPPORT, note="")


def test_a_reservation_expires_and_releases_after_a_simulated_crash(
    container: Container, acme: Actor, clock: FixedClock
) -> None:
    """The crash case: the worker holding these credits is never coming back, and nothing else in
    the system knows that (`docs/03 §1` rule 3)."""
    container.credits.subscribe(acme.scope, "starter")
    reservation = container.credits.reserve(
        acme.scope, credits=200, job_id="job_crashed", segment_id="seg0", ttl_s=3600
    )
    assert container.credits.balances(acme.scope).available == 100

    clock.advance(3601)  # the worker died an hour ago
    swept = container.credits.sweep_expired(acme.scope)

    assert [r.id for r in swept] == [reservation.id]
    assert reservation.status is ReservationStatus.EXPIRED
    assert container.credits.balances(acme.scope).available == 300
    release = container.credits.ledger_rows(acme.scope)[0]
    assert (release.kind, release.note) == (LedgerKind.RELEASE, "reservation expired")


def test_expiry_only_releases_what_was_never_spent(
    container: Container, acme: Actor, clock: FixedClock
) -> None:
    """Credits already consumed stay consumed: the vendor billed us for those generations."""
    container.credits.subscribe(acme.scope, "starter")
    reservation = container.credits.reserve(
        acme.scope, credits=200, job_id="job_crashed", segment_id="seg0", ttl_s=60
    )
    container.credits.consume(
        acme.scope, credits=45, generation_id="gen_1", reservation_id=reservation.id
    )
    clock.advance(61)
    container.credits.sweep_expired()
    balances = container.credits.balances(acme.scope)
    assert (balances.settled, balances.available, balances.open_reservations) == (255, 255, 0)


def test_reading_a_balance_sweeps_expired_reservations_first(
    container: Container, acme: Actor, clock: FixedClock
) -> None:
    """A crashed job must not make a tenant look poorer than they are on the billing screen."""
    container.credits.subscribe(acme.scope, "starter")
    container.credits.reserve(
        acme.scope, credits=250, job_id="job_crashed", segment_id="seg0", ttl_s=10
    )
    clock.advance(11)
    assert container.credits.balances(acme.scope).available == 300


def test_a_global_sweep_covers_every_tenant(
    container: Container, acme: Actor, rival: Actor, clock: FixedClock
) -> None:
    container.credits.subscribe(acme.scope, "starter")
    container.credits.subscribe(rival.scope, "starter")
    container.credits.reserve(acme.scope, credits=10, job_id="j1", segment_id="s0", ttl_s=5)
    container.credits.reserve(rival.scope, credits=20, job_id="j2", segment_id="s0", ttl_s=5)
    clock.advance(6)
    swept = container.credits.sweep_expired()
    assert len(swept) == 2
    assert container.credits.balances(acme.scope).open_reservations == 0
    assert container.credits.balances(rival.scope).open_reservations == 0


def test_job_spend_reports_consumed_reserved_and_ceiling(
    container: Container, acme: Actor
) -> None:
    container.credits.subscribe(acme.scope, "studio")
    reservation = container.credits.reserve(
        acme.scope, credits=100, job_id="job_1", segment_id="seg0"
    )
    container.credits.consume(
        acme.scope, credits=27, generation_id="gen_1", reservation_id=reservation.id
    )
    container.credits.refund(
        acme.scope, credits=9, generation_id="gen_1", note="absorbed", job_id="job_1"
    )
    spend = container.credits.job_spend(acme.scope, "job_1", ceiling_credits=108)
    assert (spend.credits_consumed, spend.credits_reserved, spend.ceiling_credits) == (18, 73, 108)


def test_balance_after_is_the_available_balance_and_matches_the_fold(
    container: Container, acme: Actor
) -> None:
    """`balance_after` is a denormalisation for audit; nothing in the logic trusts it. It must
    still be right, or a dispute is argued from a wrong number."""
    container.credits.subscribe(acme.scope, "starter")
    container.credits.reserve(acme.scope, credits=120, job_id="job_1", segment_id="seg0")
    rows = list(reversed(container.credits.ledger_rows(acme.scope)))
    assert [r.balance_after for r in rows] == [300, 180]


def test_the_reservation_records_and_the_ledger_never_disagree(
    container: Container, acme: Actor
) -> None:
    container.credits.subscribe(acme.scope, "studio")
    first = container.credits.reserve(acme.scope, credits=200, job_id="job_1", segment_id="seg0")
    container.credits.reserve(acme.scope, credits=100, job_id="job_1", segment_id="seg1")
    container.credits.consume(
        acme.scope, credits=55, generation_id="gen_1", reservation_id=first.id
    )
    rows = container.credits.ledger_rows(acme.scope, limit=1000)
    balances = container.credits.balances(acme.scope)
    assert reserved_total(rows) == balances.open_reservations == 245
    assert settled_balance(rows) == balances.settled == 1145


def test_tenants_cannot_see_each_others_credits(
    container: Container, acme: Actor, rival: Actor
) -> None:
    container.credits.subscribe(acme.scope, "studio")
    assert container.credits.balances(rival.scope).settled == 0
    assert container.credits.ledger_rows(rival.scope) == []


def test_a_reservation_is_invisible_to_another_tenant(
    container: Container, acme: Actor, rival: Actor
) -> None:
    container.credits.subscribe(acme.scope, "studio")
    reservation = container.credits.reserve(
        acme.scope, credits=10, job_id="job_1", segment_id="seg0"
    )
    with pytest.raises(NotFound):
        container.credits.release(rival.scope, reservation.id)


def test_authorize_and_reserve_is_one_step(container: Container, acme: Actor) -> None:
    container.credits.subscribe(acme.scope, "starter")
    reservation = container.credits.authorize_and_reserve(
        acme.scope,
        required_credits=300,
        reserve_credits=100,
        job_id="job_1",
        segment_id="seg0",
        estimate_basis={"clips": 6},
    )
    assert reservation.credits_reserved == 100
    assert reservation.estimate_basis == {"clips": 6}
    assert container.credits.balances(acme.scope).available == 200


def test_authorize_and_reserve_refuses_the_film_it_cannot_afford(
    container: Container, acme: Actor
) -> None:
    """The film ceiling is checked even when the first segment alone would fit.

    With chaining, starting a film that cannot finish strands every clip after the stop.
    """
    container.credits.subscribe(acme.scope, "starter")
    with pytest.raises(PaymentRequired) as excinfo:
        container.credits.authorize_and_reserve(
            acme.scope,
            required_credits=400,
            reserve_credits=50,
            job_id="job_1",
            segment_id="seg0",
        )
    assert excinfo.value.shortfall_credits == 100
    assert container.credits.balances(acme.scope).open_reservations == 0


def test_reservations_for_job_is_tenant_scoped(
    container: Container, acme: Actor, rival: Actor
) -> None:
    container.credits.subscribe(acme.scope, "studio")
    container.credits.reserve(acme.scope, credits=10, job_id="job_1", segment_id="seg0")
    assert len(container.credits.reservations_for_job(acme.scope, "job_1")) == 1
    assert container.credits.reservations_for_job(rival.scope, "job_1") == []


def test_subscription_reads_back_for_the_owning_tenant_only(
    container: Container, acme: Actor, rival: Actor
) -> None:
    container.credits.subscribe(acme.scope, "studio")
    assert container.credits.subscription(acme.scope) is not None
    assert container.credits.subscription(rival.scope) is None
