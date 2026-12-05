"""Credit arithmetic.

One rule from `docs/06 §5.1`, and everything else follows from it:

    1 credit = 1 second of 768P generation
    2K       = 1.6 credits/second        (derived: $0.13 / $0.08)

The multiplier is **derived from the vendor's price_per_second**, never hardcoded, so routing a
clip to a cheaper or credit-funded provider changes our cost without changing the user's price
(`docs/06 §4`). `Capabilities.credit_multiplier` already does that derivation; this module only
turns it into whole credits and folds it over a route.

Note the doc writes 1.6 where the quotient is **1.625** ($0.13 / $0.08). The derived value wins: a
hardcoded 1.6 would misprice the first model whose ratio is not 1.6, which is exactly the coupling
the derivation exists to avoid.

Credits are integers. A fractional credit is a reconciliation problem nobody wants to debug, so
rounding is **up, per clip**. That direction is deliberate and it is not free: a route's quote can
sit up to one credit per clip above the exact figure. The alternative, rounding the route total,
would let a segment's reservation under-cover an attempt by a credit - and with chaining a segment
that runs short strands every clip after it. Over-quoting by pennies beats stranding a film.
"""

from __future__ import annotations

import math
from dataclasses import dataclass

from pfs_contracts.domain.capabilities import MINIMAX_H3, Capabilities

#: Measured on the reference film: ~35 generations for 23 shipped clips (`docs/06 §1`).
DEFAULT_RETRY_FACTOR = 1.6

#: `docs/06 §5.1` — the draft pass is 768P, and the saving is the *user's*, not just ours.
DRAFT_RESOLUTION = "768P"


@dataclass(frozen=True)
class ClipPricing:
    """The only three facts about a clip that billing needs.

    Deliberately not a `ClipPlan`: the API prices a route, it does not contain one. Whatever the
    planner decides about devices and occluders is invisible here.
    """

    clip_id: str
    duration_s: int
    resolution: str


def clip_credits(
    clip: ClipPricing, *, caps: Capabilities = MINIMAX_H3, draft: bool = False
) -> int:
    """Credits for **one attempt** at this clip. Every attempt is metered (`docs/06 §5.1`)."""
    resolution = DRAFT_RESOLUTION if draft else clip.resolution
    multiplier = caps.credit_multiplier(resolution)
    return math.ceil(clip.duration_s * multiplier)


def first_pass_credits(
    clips: list[ClipPricing], *, caps: Capabilities = MINIMAX_H3, draft: bool = False
) -> int:
    """Cost of exactly one attempt per clip — the floor of any quote."""
    return sum(clip_credits(c, caps=caps, draft=draft) for c in clips)


def _check_cap(retry_budget_per_clip: int) -> int:
    if not 1 <= retry_budget_per_clip <= 3:
        raise ValueError("retry_budget_per_clip must be 1..3 (openapi.yaml)")
    return retry_budget_per_clip


def effective_retry_factor(retry_factor: float, *, retry_budget_per_clip: int) -> float:
    """The attempts-per-clip a quote may actually assume: the historical factor, **capped**.

    A film cannot average more attempts per clip than the user permitted. At a cap of 1 the
    measured 1.6 is not a forecast, it is an impossibility: the second attempt never happens,
    because hitting the cap **escalates** to the user with the contact sheet rather than silently
    continuing (`docs/06 §5.2` ①), and resolving that escalation generates nothing and costs
    nothing (AC-M2-15). So the 0.6 is not deferred spend, it is not spend at all.

    Stated as a factor rather than applied as a `min()` on the total, and that is the point.
    `Quote.retry_factor` is documented as *"the factor folded into `expected_credits`, so the
    client can explain the figure"*, and a client handed 1.6 beside an expected figure computed at
    1.0 cannot reproduce it — worse, a client that recomputes for itself (`AC-M2-13` allows exactly
    that, provided it says so) lands back above the ceiling in the browser. One number, one basis.
    """
    return min(retry_factor, float(_check_cap(retry_budget_per_clip)))


def expected_credits(
    clips: list[ClipPricing],
    *,
    retry_budget_per_clip: int,
    retry_factor: float = DEFAULT_RETRY_FACTOR,
    caps: Capabilities = MINIMAX_H3,
    draft: bool = False,
) -> int:
    """What Gate B shows as *likely*: one pass scaled by the retry factor the cap permits.

    Quote accuracy is an acceptance criterion (AC-M2-04), not a nicety — under pass-through
    pricing a systematically low quote is how the model turns into churn.

    **`retry_budget_per_clip` is required, with no default**, for the same reason `ceiling_credits`
    requires it and the Gate B route refuses to default it: every figure states its basis
    (`docs/06 §5.2` ①), and an expected figure computed against an unstated cap is a number nobody
    can check. It used to be absent here, which let this function quote 1.6 attempts per clip on a
    film contractually limited to one — 64 credits against a ceiling of 40, i.e. a "likely" figure
    above the worst case printed beside it, on the consumer tier's own cap of 1
    (`docs/09 §3b`). Guaranteed `<= ceiling_credits` at the same cap; pinned by
    `test_the_expected_figure_never_exceeds_the_ceiling_it_is_shown_beside`.
    """
    if retry_factor < 1.0:
        raise ValueError("retry_factor < 1.0 would quote below a single attempt")
    factor = effective_retry_factor(retry_factor, retry_budget_per_clip=retry_budget_per_clip)
    return math.ceil(first_pass_credits(clips, caps=caps, draft=draft) * factor)


def ceiling_credits(
    clips: list[ClipPricing],
    *,
    retry_budget_per_clip: int,
    caps: Capabilities = MINIMAX_H3,
    draft: bool = False,
) -> int:
    """The worst case at the approved attempt cap — the number the user actually agrees to.

    This is the figure the entitlement gate authorises against. Authorising against *expected*
    would let a film start that provably cannot finish at its own approved cap.
    """
    return first_pass_credits(clips, caps=caps, draft=draft) * _check_cap(retry_budget_per_clip)


def segment_ceiling(
    clips: list[ClipPricing],
    clip_ids: list[str],
    *,
    retry_budget_per_clip: int,
    caps: Capabilities = MINIMAX_H3,
    draft: bool = False,
) -> int:
    """Ceiling for one segment. Reservations are per segment (`docs/03 §1` rule 2)."""
    wanted = set(clip_ids)
    return ceiling_credits(
        [c for c in clips if c.clip_id in wanted],
        retry_budget_per_clip=retry_budget_per_clip,
        caps=caps,
        draft=draft,
    )


def currency_estimate(credits: int, *, sell_price_per_credit_usd: float = 0.325) -> str:
    """Indicative money for the quote screen.

    `docs/06 §5.1` prices a generated 2K second at $0.39-0.52, i.e. 1.6 credits, so a credit is
    ~$0.24-0.325. The top of the band is used: a quote that surprises upward is worse than one
    that surprises downward.
    """
    return f"~${credits * sell_price_per_credit_usd:,.2f}"
