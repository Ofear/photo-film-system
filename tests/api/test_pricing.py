"""Credit arithmetic. Every number here traces to `docs/06 §5.1`."""

from __future__ import annotations

import pytest

from pfs_api.billing.pricing import (
    ClipPricing,
    ceiling_credits,
    clip_credits,
    currency_estimate,
    effective_retry_factor,
    expected_credits,
    first_pass_credits,
    segment_ceiling,
)

ROUTE = [
    ClipPricing(clip_id="clip00", duration_s=5, resolution="2K"),
    ClipPricing(clip_id="clip01", duration_s=6, resolution="2K"),
    ClipPricing(clip_id="clip02", duration_s=4, resolution="768P"),
]

#: A route of odd durations, so per-clip round-up is in play everywhere the invariant is checked.
DRAFT_ROUTE = [
    ClipPricing(clip_id="clip00", duration_s=3, resolution="2K"),
    ClipPricing(clip_id="clip01", duration_s=7, resolution="768P"),
    ClipPricing(clip_id="clip02", duration_s=11, resolution="2K"),
]


def test_one_credit_is_one_second_of_768p() -> None:
    """The definition of the unit. If this drifts, every quote in the system drifts with it."""
    assert clip_credits(ClipPricing(clip_id="c", duration_s=7, resolution="768P")) == 7


def test_2k_multiplier_is_derived_from_vendor_price_not_the_rounded_figure() -> None:
    """$0.13 / $0.08 = **1.625**. `docs/06 §5.1` writes the multiplier as "1.6", which is that
    number rounded for prose; `Capabilities.credit_multiplier` returns the real quotient.

    Deriving it is the whole point (`docs/06 §4`): a hardcoded 1.6 would silently misprice every
    future model whose ratio is not 1.6. So 10s at 2K is ceil(16.25) = 17, not 16.
    """
    assert clip_credits(ClipPricing(clip_id="c", duration_s=10, resolution="2K")) == 17


def test_fractional_credits_round_up_per_clip() -> None:
    """3s x 1.625 = 4.875 must become 5, not 4.

    Rounding down would let a reservation under-cover an attempt, and with chaining a segment that
    runs a credit short strands every clip after it.
    """
    assert clip_credits(ClipPricing(clip_id="c", duration_s=3, resolution="2K")) == 5  # 4.875


def test_draft_pass_prices_every_clip_at_768p() -> None:
    """The draft saving is the *user's*, not just ours (`docs/06 §5.2` ②)."""
    assert first_pass_credits(ROUTE, draft=True) == 5 + 6 + 4


def test_first_pass_is_one_attempt_per_clip() -> None:
    assert first_pass_credits(ROUTE) == 9 + 10 + 4  # ceil(8.125), ceil(9.75), 4


def test_expected_credits_scale_by_the_measured_retry_factor() -> None:
    """~35 generations for 23 shipped clips on the reference film."""
    assert expected_credits(ROUTE, retry_budget_per_clip=2, retry_factor=1.6) == 37  # ceil(23*1.6)


def test_expected_credits_reject_a_retry_factor_below_one_attempt() -> None:
    with pytest.raises(ValueError, match="below a single attempt"):
        expected_credits(ROUTE, retry_budget_per_clip=2, retry_factor=0.9)


def test_ceiling_is_the_cap_times_one_pass() -> None:
    assert ceiling_credits(ROUTE, retry_budget_per_clip=3) == 69  # 23 x 3


def test_ceiling_rejects_a_cap_outside_the_contract_range() -> None:
    """`openapi.yaml` fixes 1..3. A cap of 5 is not a generous default, it is an unbounded bill."""
    with pytest.raises(ValueError, match=r"1\.\.3"):
        ceiling_credits(ROUTE, retry_budget_per_clip=5)


def test_segment_ceiling_covers_only_that_segment() -> None:
    assert segment_ceiling(ROUTE, ["clip00", "clip02"], retry_budget_per_clip=2) == 26


def test_segment_ceiling_ignores_unknown_clip_ids() -> None:
    assert segment_ceiling(ROUTE, ["nope"], retry_budget_per_clip=2) == 0


def test_currency_estimate_reads_as_indicative_money() -> None:
    assert currency_estimate(400) == "~$130.00"


# --- the expected figure cannot exceed the ceiling ------------------------- #
#
# `ceiling_credits` is "the number the user actually agrees to" and is what the entitlement gate
# authorises against. A likely-figure above it is not a rounding artefact: it is Gate B quoting a
# spend the approved cap makes impossible, on the screen whose only job is pre-disclosure
# (`docs/06 §5.2` ①).


@pytest.mark.parametrize("cap", [1, 2, 3])
def test_the_expected_figure_never_exceeds_the_ceiling_it_is_shown_beside(cap: int) -> None:
    """The invariant, over the whole contract range of caps.

    It broke at `cap = 1` and only there for the measured factor of 1.6, which is exactly the
    consumer tier's cap by design (`docs/09 §3b`) — so this was on a main path, not an edge.
    """
    for route in (ROUTE, DRAFT_ROUTE):
        for draft in (False, True):
            expected = expected_credits(route, retry_budget_per_clip=cap, draft=draft)
            ceiling = ceiling_credits(route, retry_budget_per_clip=cap, draft=draft)
            assert expected <= ceiling, f"cap={cap} draft={draft} route={route}"
            assert expected >= first_pass_credits(route, draft=draft)


def test_a_cap_of_one_quotes_exactly_one_attempt_per_clip() -> None:
    """A user who limited the film to one attempt each cannot average 1.6 of them.

    The residual 0.6 does not become spend: hitting the cap **escalates** to the user with the
    contact sheet and costs nothing to resolve (`docs/06 §5.2` ①, AC-M2-15). Quoting it as spend
    charged the user for a retry the cap forbids.
    """
    route = [ClipPricing(clip_id=f"c{i}", duration_s=5, resolution="768P") for i in range(8)]

    assert first_pass_credits(route) == 40
    assert expected_credits(route, retry_budget_per_clip=1) == 40  # was 64, above its own ceiling
    assert ceiling_credits(route, retry_budget_per_clip=1) == 40
    # Above the factor, the cap stops binding and the historical figure is used unchanged.
    assert expected_credits(route, retry_budget_per_clip=2) == 64  # ceil(40 x 1.6)
    assert expected_credits(route, retry_budget_per_clip=3) == 64


def test_the_effective_factor_is_the_cap_when_the_cap_is_the_smaller_of_the_two() -> None:
    """The clamp is stated as a factor rather than applied as a `min` on the total, because it is
    the *factor* the client is given to explain the figure with (`Quote.retry_factor`)."""
    assert effective_retry_factor(1.6, retry_budget_per_clip=1) == 1.0
    assert effective_retry_factor(1.6, retry_budget_per_clip=2) == 1.6
    assert effective_retry_factor(2.4, retry_budget_per_clip=2) == 2.0
    assert effective_retry_factor(2.4, retry_budget_per_clip=3) == 2.4


def test_expected_credits_still_reject_a_cap_outside_the_contract_range() -> None:
    """Same guard as the ceiling: the two figures share one basis or they are not comparable."""
    with pytest.raises(ValueError, match=r"1\.\.3"):
        expected_credits(ROUTE, retry_budget_per_clip=5)
