"""The entitlement gate, and where the paywall sits.

`docs/06 §5.0`: **nothing generates for free.** No free generation tier, no trial render, no
"preview" that quietly costs us model spend. A user needs (a) an active subscription and (b) a
sufficient *available* balance.

**Free access ends exactly at Gate B.** Upload, curation and the storyboard are free — a genuinely
useful preview that costs us only VLM calls, and the best conversion point there is, because the
user has just seen exactly what they are buying. The first video second is paid.

    free                                            paid
    ────────────────────────────────────────────┬──────────────────────────────
    POST   /projects                            │  POST /storyboard  (Gate B approval)
    POST   /projects/{id}/assets                │  POST /jobs
    DELETE /projects/{id}/assets/{assetId}      │  POST /jobs/{id}/clips/{clipId}/regenerate
    GET    /projects/{id}/curation              │
    POST   /projects/{id}/curation  (Gate A)    │
    GET    /projects/{id}/storyboard            │
    PUT    /projects/{id}/storyboard  (edits)   │
    GET    /jobs/{id}, /escalations, /renders   │
    POST   /jobs/{id}/clips/{clipId}/escalation │
    GET    /credits, /credits/ledger            │

`PAID_OPERATIONS` and `FREE_OPERATIONS` are that boundary as data. They are both written out rather
than one being "everything else", because "everything else is free" is the wrong default in the one
direction that costs real money: a new generating operation added to the contract would inherit free
access silently. `is_paid()` refuses to answer for an operation in neither set, and a test asserts
the two sets partition `openapi.yaml` exactly.

`editStoryboard` is on the free side for the same reason `getStoryboard` is, and it is the more
load-bearing of the two: free access ends *exactly* at Gate B **approval** (`AC-M2-06b`), because
approval is the commitment to spend. Editing is the screen where a user fixes a plan before they buy
it — reordering the photos, changing a transition, saying "no, not that one". Charging for it would
put a paywall in front of the disagreement, which is the product blocking the user again, and would
make the storyboard preview worth less exactly where it converts best.

Note the two *writes* on the free side that are not an upload or a gate:
`editStoryboard`, above, and `resolveEscalation`. The latter resolves a paused job without
generating anything, and it has to be free —
the only other way to clear an escalation is `regenerateClip`, which is charged, so a user would
have to spend money to say "this clip is fine". AC-G-04 requires exactly that judgement to be
possible (`clip_14`, `clip_16b`), and AC-M2-15 requires it to cost nothing.

The gate is enforcement point one of three (`docs/06 §5.0`); the orchestrator's per-segment
reservation and the adapter's pre-`submit()` assertion are the other two. One check is not enough
precisely because this one runs minutes or days before the spend.
"""

from __future__ import annotations

from dataclasses import dataclass

from pfs_contracts.domain.capabilities import MINIMAX_H3, Capabilities

from .billing.pricing import (
    DEFAULT_RETRY_FACTOR,
    ClipPricing,
    ceiling_credits,
    clip_credits,
    currency_estimate,
    effective_retry_factor,
    expected_credits,
    first_pass_credits,
    segment_ceiling,
)
from .billing.service import CreditService
from .errors import INSUFFICIENT_CREDITS, NO_SUBSCRIPTION
from .identity import TenantScope
from .records import StoryboardRecord

#: The operations that require an entitlement — everything past Gate B that generates.
PAID_OPERATIONS: frozenset[str] = frozenset(
    {"approveStoryboard", "createJob", "regenerateClip"}
)

#: The operations that are free, stated rather than inferred. See the module docstring.
FREE_OPERATIONS: frozenset[str] = frozenset(
    {
        "createProject",
        "listProjects",
        "addAssets",
        "deleteAsset",
        "getCuration",
        "approveCuration",
        "getStoryboard",
        "editStoryboard",
        "getJob",
        "cancelJob",
        "listEscalations",
        "resolveEscalation",
        "listRenders",
        "getCredits",
        "getLedger",
    }
)


def is_paid(operation_id: str) -> bool:
    """Whether an operation needs an entitlement.

    Raises for an operation in neither set. Returning `False` would make "unclassified" mean "free",
    which is the one default that can give away generation.
    """
    if operation_id in PAID_OPERATIONS:
        return True
    if operation_id in FREE_OPERATIONS:
        return False
    raise KeyError(
        f"{operation_id!r} is in neither PAID_OPERATIONS nor FREE_OPERATIONS; classify it "
        "explicitly rather than letting it default to free"
    )


@dataclass(frozen=True)
class ClipQuote:
    """One clip's contribution to the quote, so a single long clip's share is visible.

    `ceiling_credits` here is at the same cap as the film's, which is what makes the per-clip rows
    sum to the film ceiling instead of being a second, differently-based set of numbers.
    """

    clip_id: str
    credits_per_attempt: int
    ceiling_credits: int


@dataclass(frozen=True)
class FilmQuote:
    """What Gate B discloses, and what the gate authorises against.

    `ceiling` — not `expected` — is the authorisation basis. Authorising against the expected
    figure would let a film start that provably cannot finish at the cap the user just approved,
    and with chaining a mid-film stop strands everything after it (`docs/06 §5.0`).

    `expected` can never exceed `ceiling` at the same cap. It could, until 2026-08-20: `expected`
    took the retry factor and not the cap, so a film limited to one attempt per clip was quoted at
    1.6 of them — a "likely" figure above the worst case printed beside it. `retry_factor` below is
    therefore the **effective** factor, the measured one capped, so the two fields still reproduce
    `expected`.

    Every figure carries its **basis** — the cap it assumes, the retry factor folded into
    `expected`, and the resolution whose multiplier it used. Pre-disclosure is the user's only
    protection against silently-spent attempts (`docs/06 §5.2` ①), and a number whose basis is
    unstated cannot be pre-disclosed: the client cannot tell whether it still applies. The two
    resolutions differ by 1.625x, so a quote that might be either is a 60% error bar on the one
    number the user is asked to agree to.
    """

    first_pass: int
    expected: int
    ceiling: int
    retry_budget_per_clip: int
    draft: bool
    clips: tuple[ClipPricing, ...]
    #: The factor actually folded into `expected` — `min(historical, retry_budget_per_clip)`, not
    #: the raw measurement. A client handed 1.6 beside an expected figure computed at 1.0 cannot
    #: explain it, and one that recomputes for itself would land back above the ceiling.
    retry_factor: float = DEFAULT_RETRY_FACTOR
    per_clip: tuple[ClipQuote, ...] = ()

    @property
    def currency(self) -> str:
        return currency_estimate(self.expected)

    @property
    def resolution(self) -> str:
        """Which credit multiplier the figures used, in `openapi.yaml`'s spelling."""
        return "768p" if self.draft else "2k"


class Quoter:
    """Prices a storyboard. The route comes from S4; the credits are the API's arithmetic."""

    def __init__(self, *, caps: Capabilities = MINIMAX_H3) -> None:
        self._caps = caps

    @staticmethod
    def clip_pricing(storyboard: StoryboardRecord) -> list[ClipPricing]:
        return [
            ClipPricing(clip_id=c.clip_id, duration_s=c.duration_s, resolution=c.resolution)
            for c in storyboard.clips
        ]

    def quote(
        self,
        storyboard: StoryboardRecord,
        *,
        retry_budget_per_clip: int = 2,
        draft: bool = False,
    ) -> FilmQuote:
        clips = self.clip_pricing(storyboard)
        # The historical factor, capped by what the user permitted. Reported as the *effective*
        # figure rather than the measured one so `expected` stays reproducible from the two fields
        # the client is given — see `effective_retry_factor`.
        retry_factor = effective_retry_factor(
            storyboard.retry_factor or DEFAULT_RETRY_FACTOR,
            retry_budget_per_clip=retry_budget_per_clip,
        )
        return FilmQuote(
            first_pass=first_pass_credits(clips, caps=self._caps, draft=draft),
            expected=expected_credits(
                clips,
                retry_budget_per_clip=retry_budget_per_clip,
                retry_factor=retry_factor,
                caps=self._caps,
                draft=draft,
            ),
            ceiling=ceiling_credits(
                clips, retry_budget_per_clip=retry_budget_per_clip, caps=self._caps, draft=draft
            ),
            retry_budget_per_clip=retry_budget_per_clip,
            draft=draft,
            clips=tuple(clips),
            retry_factor=retry_factor,
            per_clip=tuple(
                ClipQuote(
                    clip_id=c.clip_id,
                    credits_per_attempt=clip_credits(c, caps=self._caps, draft=draft),
                    ceiling_credits=(
                        clip_credits(c, caps=self._caps, draft=draft) * retry_budget_per_clip
                    ),
                )
                for c in clips
            ),
        )

    def first_segment_ceiling(
        self,
        storyboard: StoryboardRecord,
        *,
        retry_budget_per_clip: int,
        draft: bool = False,
    ) -> tuple[str, int]:
        """The segment reserved at submission, and its ceiling.

        Reservations are per segment (`docs/03 §1` rule 2) — reserving the whole film up front
        would sequester credits a later segment will not need for an hour. A storyboard with no
        declared segments is treated as one segment covering the route, which is what a
        single-chain film is.
        """
        clips = self.clip_pricing(storyboard)
        if storyboard.segments:
            first = min(storyboard.segments, key=lambda s: s.ordinal)
            return (
                f"seg{first.ordinal}",
                segment_ceiling(
                    clips,
                    first.clip_ids,
                    retry_budget_per_clip=retry_budget_per_clip,
                    caps=self._caps,
                    draft=draft,
                ),
            )
        return (
            "seg0",
            ceiling_credits(
                clips, retry_budget_per_clip=retry_budget_per_clip, caps=self._caps, draft=draft
            ),
        )

    def clip_ceiling(
        self,
        storyboard: StoryboardRecord,
        clip_id: str,
        *,
        retry_budget_per_clip: int,
        draft: bool = False,
    ) -> int:
        """Cost ceiling of regenerating one clip. Regeneration is charged — it is taste, not a
        defect (`openapi.yaml` POST regenerate, `docs/06 §5.2`)."""
        clips = self.clip_pricing(storyboard)
        return segment_ceiling(
            clips,
            [clip_id],
            retry_budget_per_clip=retry_budget_per_clip,
            caps=self._caps,
            draft=draft,
        )


@dataclass(frozen=True)
class EntitlementDecision:
    allowed: bool
    reason: str | None
    required_credits: int
    available_credits: int
    shortfall_credits: int


class EntitlementGate:
    """Thin, on purpose: the decision is `CreditService.authorize`, which holds the lock.

    `check()` exists for callers that want to *report* entitlement (a UI badge) without acting on
    it. Anything that then spends must go back through `authorize`/`authorize_and_reserve` rather
    than trusting the earlier answer — the balance can move in between.
    """

    def __init__(self, credits: CreditService) -> None:
        self._credits = credits

    def check(self, scope: TenantScope, required_credits: int) -> EntitlementDecision:
        balances = self._credits.balances(scope)
        if not self._credits.has_active_subscription(scope):
            return EntitlementDecision(
                allowed=False,
                reason=NO_SUBSCRIPTION,
                required_credits=required_credits,
                available_credits=balances.available,
                shortfall_credits=max(0, required_credits - balances.available),
            )
        if balances.available < required_credits:
            return EntitlementDecision(
                allowed=False,
                reason=INSUFFICIENT_CREDITS,
                required_credits=required_credits,
                available_credits=balances.available,
                shortfall_credits=required_credits - balances.available,
            )
        return EntitlementDecision(
            allowed=True,
            reason=None,
            required_credits=required_credits,
            available_credits=balances.available,
            shortfall_credits=0,
        )

    def require(self, scope: TenantScope, required_credits: int) -> None:
        """Raise `PaymentRequired` (with the shortfall) unless entitled."""
        self._credits.authorize(scope, required_credits)
