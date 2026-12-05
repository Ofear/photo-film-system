"""Subscriptions.

There is no free generation tier (`docs/06 §5.0`). A subscription is therefore not a discount —
it is one of the two things the entitlement gate requires, alongside a sufficient balance. An
expired subscription with a healthy balance still cannot generate.

Renewal is what grants the monthly allowance, and it does so through the ledger like everything
else: a `subscription_topup` row. There is no other way credits enter an account.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timedelta
from enum import StrEnum


class SubscriptionStatus(StrEnum):
    ACTIVE = "active"
    PAST_DUE = "past_due"
    CANCELLED = "cancelled"


@dataclass(frozen=True)
class Plan:
    """The tier gate list is `docs/06 §5.1`, last row of the pricing table."""

    id: str
    name: str
    monthly_allowance: int
    max_runtime_s: int = 180
    max_resolution: str = "2K"
    max_concurrent_jobs: int = 1
    policy_pack_ids: tuple[str, ...] = ("default",)
    editor_export: bool = False
    watermark_removal: bool = False
    byo_model_key: bool = False


#: Concrete tiers. Values are illustrative; the *shape* is what the gate depends on.
PLANS: dict[str, Plan] = {
    "starter": Plan(id="starter", name="Starter", monthly_allowance=300, max_runtime_s=90),
    "studio": Plan(
        id="studio",
        name="Studio",
        monthly_allowance=1200,
        max_runtime_s=180,
        max_concurrent_jobs=3,
        editor_export=True,
        watermark_removal=True,
    ),
    "enterprise": Plan(
        id="enterprise",
        name="Enterprise",
        monthly_allowance=6000,
        max_runtime_s=600,
        max_concurrent_jobs=8,
        policy_pack_ids=("default", "brand"),
        editor_export=True,
        watermark_removal=True,
        byo_model_key=True,  # an enterprise ask (`docs/03 §4`)
    ),
}


@dataclass
class Subscription:
    tenant_id: str
    plan_id: str
    status: SubscriptionStatus = SubscriptionStatus.ACTIVE
    renews_at: datetime | None = None
    last_topup_at: datetime | None = None
    cancelled_at: datetime | None = None
    period_days: int = 30
    topups: list[str] = field(default_factory=list)

    @property
    def plan(self) -> Plan:
        return PLANS[self.plan_id]

    @property
    def monthly_allowance(self) -> int:
        return self.plan.monthly_allowance

    def is_active_at(self, now: datetime) -> bool:
        """Lapsed *and* cancelled both read as inactive.

        A subscription whose period ended without renewal is not active, whatever its stored
        status says — otherwise a failed billing webhook silently becomes free generation.
        """
        if self.status is not SubscriptionStatus.ACTIVE:
            return False
        return self.renews_at is None or self.renews_at > now

    def advance_period(self, now: datetime) -> datetime:
        self.last_topup_at = now
        self.renews_at = now + timedelta(days=self.period_days)
        return self.renews_at
