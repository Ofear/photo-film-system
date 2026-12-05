"""The two folds, as pure functions.

`docs/03 §1`: never store a mutable balance. These tests pin the fold membership, because the whole
anti-oversell design rests on `available` excluding what reservations hold.
"""

from __future__ import annotations

from datetime import UTC, datetime

from pfs_api.billing.ledger import (
    RESERVATION_REF,
    SETTLED_KINDS,
    LedgerKind,
    LedgerRow,
    available_balance,
    reserved_total,
    settled_balance,
)

TS = datetime(2026, 1, 1, tzinfo=UTC)


def row(
    kind: LedgerKind,
    delta: int,
    *,
    ref_type: str = "test",
    ref_id: str = "r1",
    meta: dict[str, object] | None = None,
) -> LedgerRow:
    return LedgerRow(
        id=f"led-{kind.value}-{delta}-{ref_id}",
        tenant_id="ten_1",
        ts=TS,
        delta_credits=delta,
        kind=kind,
        ref_type=ref_type,
        ref_id=ref_id,
        balance_after=0,
        meta=dict(meta or {}),
    )


def test_settled_fold_membership_matches_the_data_model() -> None:
    """Verbatim from `docs/03 §1`. Adding `reserve` here is how you build an overselling system."""
    assert set(SETTLED_KINDS) == {
        LedgerKind.GRANT,
        LedgerKind.SUBSCRIPTION_TOPUP,
        LedgerKind.CONSUME,
        LedgerKind.REFUND,
        LedgerKind.EXPIRY,
        LedgerKind.ADJUSTMENT,
    }


def test_reserve_and_release_never_touch_the_settled_balance() -> None:
    """A reservation is not a charge. If it moved `settled`, releasing it would look like income."""
    rows = [
        row(LedgerKind.GRANT, 100),
        row(LedgerKind.RESERVE, -60, ref_type=RESERVATION_REF, ref_id="res_1"),
        row(LedgerKind.RELEASE, 60, ref_type=RESERVATION_REF, ref_id="res_1"),
    ]
    assert settled_balance(rows) == 100


def test_settled_folds_every_settling_kind() -> None:
    rows = [
        row(LedgerKind.GRANT, 100),
        row(LedgerKind.SUBSCRIPTION_TOPUP, 300),
        row(LedgerKind.CONSUME, -40),
        row(LedgerKind.REFUND, 10),
        row(LedgerKind.EXPIRY, -20),
        row(LedgerKind.ADJUSTMENT, 5),
    ]
    assert settled_balance(rows) == 355


def test_available_is_settled_minus_open_reservations() -> None:
    rows = [row(LedgerKind.GRANT, 100)]
    assert available_balance(rows, 60) == 40


def test_available_can_go_negative_under_pass_through() -> None:
    """A pathological clip against a stale ceiling is a real state, not an impossible one.

    Billing is full pass-through: the charge already happened at the vendor, so the fold has to be
    able to represent it. The response is pausing the job, not denying the arithmetic.
    """
    rows = [row(LedgerKind.GRANT, 10), row(LedgerKind.CONSUME, -25)]
    assert settled_balance(rows) == -15
    assert available_balance(rows, 0) == -15


def test_reserved_total_folded_from_rows_shrinks_as_a_reservation_is_consumed() -> None:
    """Cross-check for the reservation records: rows alone must give the same open total."""
    rows = [
        row(LedgerKind.GRANT, 100),
        row(LedgerKind.RESERVE, -60, ref_type=RESERVATION_REF, ref_id="res_1"),
        row(LedgerKind.CONSUME, -20, ref_id="gen_1", meta={"reservation_id": "res_1"}),
    ]
    assert reserved_total(rows) == 40


def test_reserved_total_clamps_when_a_pass_through_charge_exceeds_the_reservation() -> None:
    """A reservation cannot go negative; the overspend lands on the settled balance instead."""
    rows = [
        row(LedgerKind.RESERVE, -10, ref_type=RESERVATION_REF, ref_id="res_1"),
        row(LedgerKind.CONSUME, -25, ref_id="gen_1", meta={"reservation_id": "res_1"}),
    ]
    assert reserved_total(rows) == 0


def test_reserved_total_ignores_a_consume_not_tied_to_a_reservation() -> None:
    rows = [
        row(LedgerKind.RESERVE, -10, ref_type=RESERVATION_REF, ref_id="res_1"),
        row(LedgerKind.CONSUME, -5, ref_id="gen_1"),
    ]
    assert reserved_total(rows) == 10
