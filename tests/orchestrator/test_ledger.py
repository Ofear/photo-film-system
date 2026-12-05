"""Credits: two balance folds, per-segment reservations, one row per generation."""

from __future__ import annotations

import pytest

from pfs_contracts.domain.capabilities import MINIMAX_H3
from pfs_contracts.domain.enums import FailureKind
from pfs_orchestrator.ledger import (
    MC,
    SETTLING_KINDS,
    GenerationRecord,
    InMemoryCreditLedger,
    InsufficientCredits,
    LedgerKind,
    ReservationStatus,
    clip_credits_mc,
    recompute_balances,
    segment_ceiling_mc,
)
from pfs_orchestrator.simulation import build_film_plan


@pytest.fixture
def ledger() -> InMemoryCreditLedger:
    led = InMemoryCreditLedger()
    led.grant("t1", 100 * MC)
    return led


# --------------------------------------------------------------------------- #
# Pricing
# --------------------------------------------------------------------------- #


def test_a_credit_is_one_second_of_768p_and_2k_costs_1_point_6():
    """`docs/06 §5.1`, derived from vendor price ($0.13 / $0.08)."""
    assert clip_credits_mc(MINIMAX_H3, "768P", 5) == 5 * MC
    assert clip_credits_mc(MINIMAX_H3, "2K", 5) == round(5 * (0.13 / 0.08) * MC)


def test_credits_are_integers_so_a_fractional_multiplier_cannot_drift():
    """A 7-second 2K clip is 11.375 credits. Stored as milli-credits, it stays exact across the
    thousands of rows a reconciliation adds up."""
    per_clip = clip_credits_mc(MINIMAX_H3, "2K", 7)
    assert isinstance(per_clip, int)
    assert per_clip * 1000 == sum(per_clip for _ in range(1000))


def test_a_segment_reserves_the_attempt_ceiling_not_the_expected_retry_factor():
    """`docs/06 §5.3`: reserving the expectation leaves a user with exactly the quoted balance
    stalled mid-film on their first retry, and a mid-chain stall strands the rest."""
    plan = build_film_plan(clips=6, segments=1, retry_budget=2)
    segment = plan.segments[0]
    per_generation = clip_credits_mc(MINIMAX_H3, "768P", 5)
    assert segment_ceiling_mc(segment, MINIMAX_H3, 2) == 6 * per_generation * 2
    assert segment_ceiling_mc(segment, MINIMAX_H3, 3) == 6 * per_generation * 3


# --------------------------------------------------------------------------- #
# The two folds
# --------------------------------------------------------------------------- #


def test_balance_is_a_fold_never_a_stored_number(ledger):
    assert ledger.settled_balance_mc("t1") == 100 * MC
    assert recompute_balances(ledger.entries, "t1") == ledger.settled_balance_mc("t1")


def test_a_reservation_moves_available_but_not_settled(ledger):
    """`docs/03 §1`: generation authorises against AVAILABLE, never settled. Otherwise two
    concurrent jobs both pass the check and oversell."""
    ledger.reserve(
        tenant_id="t1", job_id="j", segment_id="s1", credits_mc=40 * MC, now=0.0, ttl_s=100.0
    )
    assert ledger.settled_balance_mc("t1") == 100 * MC
    assert ledger.available_balance_mc("t1") == 60 * MC


def test_reserve_and_release_are_recorded_but_excluded_from_the_settled_fold(ledger):
    reservation = ledger.reserve(
        tenant_id="t1", job_id="j", segment_id="s1", credits_mc=40 * MC, now=0.0, ttl_s=100.0
    )
    ledger.release(reservation.id, now=1.0)
    kinds = [e.kind for e in ledger.entries]
    assert LedgerKind.RESERVE in kinds and LedgerKind.RELEASE in kinds
    assert LedgerKind.RESERVE not in SETTLING_KINDS
    assert ledger.settled_balance_mc("t1") == 100 * MC


def test_a_second_reservation_cannot_oversell_what_the_first_encumbered(ledger):
    ledger.reserve(
        tenant_id="t1", job_id="j", segment_id="s1", credits_mc=70 * MC, now=0.0, ttl_s=100.0
    )
    with pytest.raises(InsufficientCredits) as exc:
        ledger.reserve(
            tenant_id="t1", job_id="j", segment_id="s2", credits_mc=70 * MC, now=0.0, ttl_s=100.0
        )
    assert exc.value.shortfall_mc == 40 * MC


def test_the_shortfall_is_carried_on_the_error_because_that_is_what_the_user_is_shown(ledger):
    """`docs/06 §5.0`: 402 payment_required WITH the shortfall."""
    with pytest.raises(InsufficientCredits) as exc:
        ledger.reserve(
            tenant_id="t1", job_id="j", segment_id="s", credits_mc=250 * MC, now=0.0, ttl_s=1.0
        )
    assert exc.value.shortfall_mc == 150 * MC
    assert "short" in str(exc.value)


# --------------------------------------------------------------------------- #
# Consume / release / expire
# --------------------------------------------------------------------------- #


def test_consume_draws_down_settled_and_frees_the_encumbrance(ledger):
    reservation = ledger.reserve(
        tenant_id="t1", job_id="j", segment_id="s1", credits_mc=40 * MC, now=0.0, ttl_s=100.0
    )
    ledger.consume(reservation.id, 10 * MC, ref_id="gen-1", now=1.0)
    assert ledger.settled_balance_mc("t1") == 90 * MC
    # available must not double-count: the consumed 10 left settled AND the reservation.
    assert ledger.available_balance_mc("t1") == 60 * MC
    assert ledger.reservation(reservation.id).remaining_mc == 30 * MC


def test_the_unspent_remainder_comes_back_on_release(ledger):
    reservation = ledger.reserve(
        tenant_id="t1", job_id="j", segment_id="s1", credits_mc=40 * MC, now=0.0, ttl_s=100.0
    )
    ledger.consume(reservation.id, 10 * MC, ref_id="gen-1", now=1.0)
    assert ledger.release(reservation.id, now=2.0) == 30 * MC
    assert ledger.available_balance_mc("t1") == 90 * MC
    assert ledger.reservation(reservation.id).status is ReservationStatus.CONSUMED


def test_release_is_idempotent_because_pause_and_completion_both_reach_it(ledger):
    reservation = ledger.reserve(
        tenant_id="t1", job_id="j", segment_id="s1", credits_mc=40 * MC, now=0.0, ttl_s=100.0
    )
    assert ledger.release(reservation.id, now=1.0) == 40 * MC
    assert ledger.release(reservation.id, now=2.0) == 0


def test_consuming_a_closed_reservation_is_refused(ledger):
    reservation = ledger.reserve(
        tenant_id="t1", job_id="j", segment_id="s1", credits_mc=40 * MC, now=0.0, ttl_s=100.0
    )
    ledger.release(reservation.id, now=1.0)
    with pytest.raises(RuntimeError, match="spent twice"):
        ledger.consume(reservation.id, 1 * MC, ref_id="gen-1", now=2.0)


def test_consuming_more_than_remains_is_refused(ledger):
    reservation = ledger.reserve(
        tenant_id="t1", job_id="j", segment_id="s1", credits_mc=10 * MC, now=0.0, ttl_s=100.0
    )
    with pytest.raises(InsufficientCredits):
        ledger.consume(reservation.id, 11 * MC, ref_id="gen-1", now=1.0)


def test_reservations_expire_so_a_crashed_job_cannot_sequester_credits(ledger):
    """`docs/03 §1` rule 3."""
    reservation = ledger.reserve(
        tenant_id="t1", job_id="j", segment_id="s1", credits_mc=40 * MC, now=0.0, ttl_s=60.0
    )
    assert ledger.expire_due(now=59.0) == []
    assert ledger.expire_due(now=60.0) == [reservation.id]
    assert ledger.reservation(reservation.id).status is ReservationStatus.EXPIRED
    assert ledger.available_balance_mc("t1") == 100 * MC
    assert ledger.open_reservations("j") == []


def test_the_denormalised_balance_column_matches_an_independent_refold(ledger):
    reservation = ledger.reserve(
        tenant_id="t1", job_id="j", segment_id="s1", credits_mc=40 * MC, now=0.0, ttl_s=100.0
    )
    ledger.consume(reservation.id, 12 * MC, ref_id="gen-1", now=1.0)
    settling = [e for e in ledger.entries if e.kind in SETTLING_KINDS]
    assert settling[-1].balance_after_mc == recompute_balances(ledger.entries, "t1")


# --------------------------------------------------------------------------- #
# The pass-through billing rule, as a model invariant
# --------------------------------------------------------------------------- #


def _record(**overrides) -> GenerationRecord:
    base = dict(
        id="g1",
        clip_id="clip-01",
        attempt=1,
        mutation_token="a1",
        model_id="fake-h3",
        resolution="768P",
        duration_s=5,
    )
    return GenerationRecord(**{**base, **overrides})


def test_a_charged_generation_must_pass_the_charge_through():
    """`docs/06 §5.2`: if the vendor charged us, the user is charged. No absorption."""
    with pytest.raises(ValueError, match="No absorption"):
        _record(vendor_charged=True, credits_mc=0)


def test_we_never_invent_a_charge_the_vendor_did_not_make():
    with pytest.raises(ValueError, match="never invent a charge"):
        _record(vendor_charged=False, credits_mc=5000)


def test_an_absorbed_duplicate_is_never_billed_to_the_user():
    """The one indefensible charge in the system (`CLAUDE.md` rule 7)."""
    with pytest.raises(ValueError, match="indefensible"):
        _record(vendor_charged=True, credits_mc=5000, absorbed=True)

    absorbed = _record(vendor_charged=True, credits_mc=0, absorbed=True, failure_kind=FailureKind.STALLED)
    assert absorbed.credits_mc == 0


def test_a_non_billable_outcome_still_writes_a_zero_credit_row():
    """`docs/06 §5.3` and AC-M1-09: if unbilled attempts are not recorded, first-attempt pass
    rate becomes invisible in BI and a systematically low quote turns into churn."""
    for kind in (FailureKind.BALANCE, FailureKind.API_ERROR, FailureKind.INVALID_PAYLOAD):
        row = _record(vendor_charged=False, credits_mc=0, failure_kind=kind)
        assert row.credits_mc == 0 and row.failure_kind is kind


def test_a_refund_is_a_ledger_row_not_a_negative_generation():
    with pytest.raises(ValueError, match="not be negative"):
        _record(vendor_charged=True, credits_mc=-1)


def test_record_generation_appends_without_touching_a_balance(ledger):
    """A generation row is a measurement, not a movement. The `consume` that pays for it is a
    separate ledger entry, which is why a zero-credit row can exist at all (AC-M1-09)."""
    before = ledger.settled_balance_mc("t1")
    ledger.record_generation(_record(id="g1", failure_kind=FailureKind.API_ERROR))
    ledger.record_generation(_record(id="g2", vendor_charged=True, credits_mc=5000))

    assert [g.id for g in ledger.generations] == ["g1", "g2"]
    assert ledger.settled_balance_mc("t1") == before
