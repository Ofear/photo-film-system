"""Property test: no sequence of operations may make a fold disagree with the events.

This is the strongest statement the billing engine can make about itself. Random sequences of every
mutation the service exposes are applied, and after each one four things must hold:

1. `settled` equals the fold over the rows.
2. `available` equals `settled` minus the open reservation remainders.
3. `reserved_total()` — folded from the **rows alone** — equals those remainders. The reservation
   records and the ledger can never disagree, or a dispute becomes unarguable.
4. Every historical row's `balance_after` is reproducible from the prefix of rows before it, so the
   denormalisation is verifiable at every point in the past, not just at the tip.

Seeded `random`, not hypothesis: no new dependency, and a failing seed is a permanent regression
test rather than a shrink that has to be re-found.
"""

from __future__ import annotations

import contextlib
import random

import pytest

from pfs_api.billing.ledger import (
    LedgerRow,
    reserved_total,
    settled_balance,
)
from pfs_api.billing.reservations import Reservation
from pfs_api.clock import FixedClock
from pfs_api.container import Container
from pfs_api.errors import PaymentRequired
from pfs_api.identity import Role, TenantScope

OPERATIONS = (
    "grant",
    "reserve",
    "release",
    "consume_against_reservation",
    "consume_bare",
    "unbilled",
    "refund",
    "expiry_sweep",
    "credit_expiry",
    "goodwill",
)


def _open_remainders(container: Container, scope: TenantScope) -> int:
    reservations: list[Reservation] = container.reservations.open_for_tenant(scope)  # type: ignore[attr-defined]
    return sum(r.remaining for r in reservations)


def _assert_invariants(container: Container, scope: TenantScope) -> None:
    rows: list[LedgerRow] = container.credits.ledger_rows(scope, limit=10_000)
    chronological = list(reversed(rows))
    balances = container.credits.balances(scope)

    assert balances.settled == settled_balance(chronological)
    assert balances.open_reservations == _open_remainders(container, scope)
    assert balances.available == balances.settled - balances.open_reservations
    assert reserved_total(chronological) == balances.open_reservations

    for index, row in enumerate(chronological):
        prefix = chronological[: index + 1]
        assert row.balance_after == settled_balance(prefix) - reserved_total(prefix), (
            f"row {row.id} ({row.kind.value}) stamped {row.balance_after} but its own prefix "
            f"folds to {settled_balance(prefix) - reserved_total(prefix)}"
        )


@pytest.mark.parametrize("seed", [1, 2, 3, 7, 11, 42, 1234, 99991])
def test_no_operation_sequence_makes_a_fold_disagree_with_the_events(seed: int) -> None:
    rng = random.Random(seed)
    clock = FixedClock()
    container = Container(clock=clock)
    tenant, _ = container.provision(
        tenant_name="Property", email="p@t.test", token="tok", role=Role.SUPPORT
    )
    scope = TenantScope(tenant_id=tenant.id)
    container.credits.subscribe(scope, "studio")

    generations = 0
    for step in range(120):
        op = rng.choice(OPERATIONS)
        open_reservations = container.reservations.open_for_tenant(scope)  # type: ignore[attr-defined]

        if op == "grant":
            container.credits.grant(scope, rng.randint(1, 200), note=f"step {step}")
        elif op == "reserve":
            # A refusal must leave nothing behind. The invariant check below proves it.
            with contextlib.suppress(PaymentRequired):
                container.credits.reserve(
                    scope,
                    credits=rng.randint(1, 400),
                    job_id=f"job_{rng.randint(1, 3)}",
                    segment_id=f"seg{rng.randint(0, 3)}",
                    ttl_s=rng.choice([1, 60, 3600]),
                )
        elif op == "release" and open_reservations:
            container.credits.release(scope, rng.choice(open_reservations).id)
        elif op == "consume_against_reservation" and open_reservations:
            generations += 1
            reservation = rng.choice(open_reservations)
            # Deliberately allowed to exceed the reservation: full pass-through means the vendor
            # already charged us, so the engine must be able to record it.
            container.credits.consume(
                scope,
                credits=rng.randint(1, reservation.credits_reserved + 40),
                generation_id=f"gen_{generations}",
                reservation_id=reservation.id,
            )
        elif op == "consume_bare":
            generations += 1
            container.credits.consume(
                scope, credits=rng.randint(1, 60), generation_id=f"gen_{generations}"
            )
        elif op == "unbilled":
            generations += 1
            container.credits.record_unbilled_generation(
                scope,
                generation_id=f"gen_{generations}",
                failure_kind=rng.choice(["api_error", "balance", "invalid_payload"]),
            )
        elif op == "refund" and generations:
            container.credits.refund(
                scope,
                credits=rng.randint(1, 40),
                generation_id=f"gen_{rng.randint(1, generations)}",
                note="goodwill or absorbed duplicate",
            )
        elif op == "expiry_sweep":
            clock.advance(rng.choice([0, 5, 120, 4000]))
            container.credits.sweep_expired(scope)
        elif op == "credit_expiry":
            container.credits.expire_credits(scope, rng.randint(1, 50), note="lapsed")
        elif op == "goodwill":
            container.credits.goodwill_adjustment(
                scope, rng.randint(-30, 30), actor_role=Role.SUPPORT, note="support decision"
            )

        _assert_invariants(container, scope)


def test_a_refused_reservation_leaves_no_trace() -> None:
    """A 402 must not half-write. The property test covers this, but it is worth stating alone."""
    container = Container()
    tenant, _ = container.provision(tenant_name="T", email="t@t.test", token="tok")
    scope = TenantScope(tenant_id=tenant.id)
    container.credits.subscribe(scope, "starter")
    before = container.credits.ledger_rows(scope, limit=100)

    with pytest.raises(PaymentRequired):
        container.credits.reserve(scope, credits=10_000, job_id="job_1", segment_id="seg0")

    assert container.credits.ledger_rows(scope, limit=100) == before
    assert container.credits.balances(scope).open_reservations == 0
