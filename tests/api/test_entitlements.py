"""The entitlement gate, the quoter, and the small pieces the routes lean on.

`EntitlementGate.check` reports without acting, for a UI badge. `require` acts. The distinction
matters: anything that goes on to spend must re-authorise inside the lock rather than trusting an
earlier answer, because the balance can move in between.
"""

from __future__ import annotations

import math
from datetime import UTC, datetime

import pytest

from pfs_api.billing.subscriptions import PLANS
from pfs_api.clock import FixedClock, SystemClock, iso
from pfs_api.container import Container
from pfs_api.entitlements import PAID_OPERATIONS, EntitlementGate, Quoter
from pfs_api.errors import PaymentRequired
from pfs_api.records import SegmentRecord, StoryboardRecord

from .conftest import CEILING_AT_2, FIRST_PASS_CREDITS, Actor, Seeder


def test_check_reports_no_subscription_without_raising(
    container: Container, acme: Actor
) -> None:
    decision = EntitlementGate(container.credits).check(acme.scope, 100)
    assert decision.allowed is False
    assert decision.reason == "no_subscription"
    assert decision.shortfall_credits == 100


def test_check_reports_the_shortfall_when_credits_are_short(
    container: Container, seed: Seeder, acme: Actor
) -> None:
    seed.subscribe(acme, "studio", grant=False)
    container.credits.grant(acme.scope, 40)
    decision = EntitlementGate(container.credits).check(acme.scope, 100)
    assert (decision.reason, decision.available_credits, decision.shortfall_credits) == (
        "insufficient_credits",
        40,
        60,
    )


def test_check_allows_an_entitled_tenant(container: Container, seed: Seeder, acme: Actor) -> None:
    seed.subscribe(acme, "studio")
    decision = EntitlementGate(container.credits).check(acme.scope, 100)
    assert (decision.allowed, decision.reason, decision.shortfall_credits) == (True, None, 0)


def test_require_raises_payment_required(container: Container, acme: Actor) -> None:
    with pytest.raises(PaymentRequired):
        EntitlementGate(container.credits).require(acme.scope, 100)


def test_require_passes_for_an_entitled_tenant(
    container: Container, seed: Seeder, acme: Actor
) -> None:
    seed.subscribe(acme, "studio")
    EntitlementGate(container.credits).require(acme.scope, 100)


def test_the_paid_operations_are_exactly_the_three_past_gate_b() -> None:
    """If a fourth appears here without a design change, the paywall has moved by accident."""
    assert set(PAID_OPERATIONS) == {"approveStoryboard", "createJob", "regenerateClip"}


def test_the_quote_uses_the_storyboards_retry_factor(seed: Seeder, acme: Actor) -> None:
    storyboard = seed.storyboard(acme, "prj_x")
    storyboard.retry_factor = 2.0
    quote = Quoter().quote(storyboard, retry_budget_per_clip=2)
    assert quote.expected == FIRST_PASS_CREDITS * 2
    assert quote.ceiling == CEILING_AT_2


def test_the_quote_falls_back_to_the_measured_retry_factor(seed: Seeder, acme: Actor) -> None:
    """No learned factor yet means the reference film's measured 1.6, not 1.0."""
    storyboard = seed.storyboard(acme, "prj_x")
    storyboard.retry_factor = None
    assert Quoter().quote(storyboard, retry_budget_per_clip=2).expected == 87


def test_clip_pricing_carries_only_duration_and_resolution(seed: Seeder, acme: Actor) -> None:
    """The API prices a route; it does not contain one. Devices and occluders are invisible here."""
    storyboard = seed.storyboard(acme, "prj_x")
    pricing = Quoter.clip_pricing(storyboard)
    assert len(pricing) == 6
    assert pricing[0].duration_s == 5
    assert pricing[0].resolution == "2K"


def test_a_storyboard_with_no_declared_segments_is_treated_as_one_chain(
    acme: Actor,
) -> None:
    """Which is what a single-chain film is. Reserving nothing would be the wrong fallback."""
    storyboard = StoryboardRecord(project_id="prj_x", tenant_id=acme.tenant_id, clips=[], segments=[])
    assert Quoter().first_segment_ceiling(storyboard, retry_budget_per_clip=2) == ("seg0", 0)


def test_the_first_segment_is_the_lowest_ordinal_not_the_first_listed(
    seed: Seeder, acme: Actor
) -> None:
    """Segments generate in parallel, so their order in the list is not their order in the film."""
    storyboard = seed.storyboard(acme, "prj_x")
    storyboard.segments = [
        SegmentRecord(ordinal=1, clip_ids=["clip03", "clip04", "clip05"]),
        SegmentRecord(ordinal=0, clip_ids=["clip00"]),
    ]
    segment_id, ceiling = Quoter().first_segment_ceiling(storyboard, retry_budget_per_clip=2)
    assert (segment_id, ceiling) == ("seg0", 18)


def test_the_clip_ceiling_is_one_clip_at_the_approved_cap(seed: Seeder, acme: Actor) -> None:
    storyboard = seed.storyboard(acme, "prj_x")
    assert Quoter().clip_ceiling(storyboard, "clip00", retry_budget_per_clip=3) == 27
    assert Quoter().clip_ceiling(storyboard, "clip00", retry_budget_per_clip=3, draft=True) == 15


def test_plans_gate_runtime_resolution_concurrency_and_features() -> None:
    """The tier gate list from `docs/06 §5.1`. Shape matters more than the numbers."""
    assert PLANS["starter"].max_concurrent_jobs == 1
    assert PLANS["studio"].editor_export is True
    assert PLANS["enterprise"].byo_model_key is True  # an enterprise ask (`docs/03 §4`)
    assert PLANS["starter"].byo_model_key is False


def test_renew_due_renews_only_lapsed_active_subscriptions(
    container: Container, acme: Actor, rival: Actor, clock: FixedClock
) -> None:
    container.credits.subscribe(acme.scope, "starter")
    container.credits.subscribe(rival.scope, "starter")
    container.credits.cancel_subscription(rival.scope)

    assert container.credits.renew_due() == []  # nothing is due yet

    clock.advance(31 * 24 * 3600)
    renewed = container.credits.renew_due()

    assert [s.tenant_id for s in renewed] == [acme.tenant_id]
    assert container.credits.balances(acme.scope).settled == 600
    assert container.credits.balances(rival.scope).settled == 300  # cancelled, not topped up


def test_the_system_clock_is_utc_aware() -> None:
    """A naive datetime in a ledger is a future outage."""
    now = SystemClock().now()
    assert now.tzinfo is not None
    assert now.utcoffset() == UTC.utcoffset(None)


def test_iso_renders_a_z_suffix() -> None:
    """`openapi.yaml` types timestamps as date-time; the TS client parses `Z`."""
    assert iso(datetime(2026, 9, 12, 8, 30, tzinfo=UTC)) == "2026-09-12T08:30:00Z"


def test_the_fixed_clock_only_moves_when_a_test_moves_it() -> None:
    clock = FixedClock()
    first = clock.now()
    assert clock.now() == first
    assert clock.advance(60) == first.replace(minute=1)


# --- the quote's two figures are consistent at every cap ------------------- #


@pytest.mark.parametrize("cap", [1, 2, 3])
def test_the_quoted_expected_never_exceeds_the_quoted_ceiling(
    cap: int, seed: Seeder, acme: Actor
) -> None:
    """The invariant at the level the routes actually use, not just the arithmetic beneath it.

    `ceiling` is what the entitlement gate authorises against and what the user agrees to. An
    `expected` above it means Gate B is showing a likely spend the approved cap makes impossible.
    """
    quote = Quoter().quote(seed.storyboard(acme, "prj_x"), retry_budget_per_clip=cap)

    assert quote.expected <= quote.ceiling
    assert quote.expected >= quote.first_pass


@pytest.mark.parametrize("cap", [1, 2, 3])
def test_expected_is_reproducible_from_the_two_fields_the_client_is_given(
    cap: int, seed: Seeder, acme: Actor
) -> None:
    """`Quote.retry_factor` exists so the client can explain `expected_credits` (`AC-M2-13`).

    That only holds if the reported factor is the **effective** one. Reporting the raw measured 1.6
    beside a figure computed at 1.0 would leave the client unable to reproduce the number — and a
    client that recomputes for another cap would land above its own ceiling.
    """
    quote = Quoter().quote(seed.storyboard(acme, "prj_x"), retry_budget_per_clip=cap)

    assert quote.expected == math.ceil(quote.first_pass * quote.retry_factor)
    assert quote.retry_factor <= cap


def test_a_cap_of_one_is_quoted_as_exactly_one_pass(seed: Seeder, acme: Actor) -> None:
    """The consumer tier's cap by design (`docs/09 §3b`), so this is a main path.

    It used to quote `ceil(54 x 1.6) = 87` against a ceiling of 54. The residual 0.6 of an attempt
    is not deferred spend: hitting the cap escalates to the user, and resolving an escalation
    generates nothing and costs nothing (AC-M2-15).
    """
    quote = Quoter().quote(seed.storyboard(acme, "prj_x"), retry_budget_per_clip=1)

    assert (quote.first_pass, quote.expected, quote.ceiling) == (
        FIRST_PASS_CREDITS,
        FIRST_PASS_CREDITS,
        FIRST_PASS_CREDITS,
    )
    assert quote.retry_factor == 1.0


def test_the_ceiling_still_moves_with_the_cap(seed: Seeder, acme: Actor) -> None:
    """`AC-M2-13`, guarded against the clamp being applied in the wrong place. Clamping the
    *ceiling* would make the selector the user is asked to choose with stop responding."""
    storyboard = seed.storyboard(acme, "prj_x")

    ceilings = [Quoter().quote(storyboard, retry_budget_per_clip=c).ceiling for c in (1, 2, 3)]

    assert ceilings == [FIRST_PASS_CREDITS, CEILING_AT_2, FIRST_PASS_CREDITS * 3]
    assert len(set(ceilings)) == 3
