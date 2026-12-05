"""Balances, subscription state, and the ledger.

Two balances, deliberately (`openapi.yaml` /credits). Authorisation uses `available` — settled minus
open reservations — because using `settled` lets two concurrent jobs both pass the check and
oversell. Both are folds over the append-only ledger; neither is stored.
"""

from __future__ import annotations

from fastapi import APIRouter, Query

from ..deps import Caller, Ctx
from ..projections import project_credits, project_ledger_row
from ..schemas import CreditsView, LedgerEntry

router = APIRouter(tags=["credits"])


@router.get("/credits", response_model=CreditsView, response_model_exclude_none=True)
def get_credits(ctx: Ctx, caller: Caller) -> CreditsView:
    """Folded fresh on every read, with expired reservations swept first.

    A crashed job must not make a tenant look poorer than they are, and nothing else in the system
    knows that the job holding those credits is never coming back (`docs/03 §1` rule 3).
    """
    balances = ctx.credits.balances(caller.scope)
    subscription = ctx.credits.subscription(caller.scope)
    return project_credits(
        settled=balances.settled,
        available=balances.available,
        open_reservations=balances.open_reservations,
        subscription=subscription,
        active=ctx.credits.has_active_subscription(caller.scope),
    )


@router.get("/credits/ledger", response_model=list[LedgerEntry])
def get_ledger(
    ctx: Ctx,
    caller: Caller,
    limit: int = Query(default=50, ge=1, le=500),
) -> list[LedgerEntry]:
    """Newest first. Append-only: corrections are new `adjustment` rows, never edits.

    This endpoint is what makes a billing dispute answerable. Every row carries what changed, why,
    and what the available balance was immediately afterwards.
    """
    return [project_ledger_row(r) for r in ctx.credits.ledger_rows(caller.scope, limit)]
