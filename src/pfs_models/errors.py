"""The one error condition the contract taxonomy has no kind for.

Everything else now maps onto `pfs_contracts.domain.errors`: 402/1008 → `BalanceExhausted`,
a rejected body → `InvalidPayload`, 4xx/5xx and transport → `ProviderApiError`, a download
that stopped progressing → `DownloadStalled`. Those are gone from this module.

What remains is a response we cannot interpret — no `task_id`, no `updated_at`, a status
string we do not recognise. It is not `InvalidPayload` (the provider did not reject our
request; it accepted it and then answered in a shape we do not understand), and it is not a
transient `ProviderApiError` either, because one variant of it is dangerous in a way no
existing `FailureKind` expresses. Filed as CCR-M-04.
"""

from __future__ import annotations

from pfs_contracts.domain.enums import FailureKind
from pfs_contracts.domain.errors import ProviderError


class ProviderContractError(ProviderError):
    """The provider's response did not carry something the contract requires.

    Subclasses `ProviderError` so `except ProviderError` catches it and `.kind` works — the
    orchestrator branches on data and must not need a new `except` clause for this.

    `may_have_been_charged` is the part that matters. A malformed *poll* response costs
    nothing to re-poll. A **submit** response with no `task_id` is the opposite: a generation
    may already be running and billable, so resubmitting is the exact mistake `docs/06 §5.2`
    warns about — paying twice for one clip. `FailureKind` has no member for "outcome
    unknown, possibly charged", and `vendor_charged` is derived from `kind`, so it answers
    False here and would be wrong. Callers must read this flag, not that property.
    """

    kind = FailureKind.API_ERROR

    def __init__(self, message: str = "", *, may_have_been_charged: bool = False) -> None:
        super().__init__(message)
        self.may_have_been_charged = may_have_been_charged

    @property
    def vendor_charged(self) -> bool:
        """Deliberately not a plain False. The honest answer is "unknown", and the caller has
        to decide; raising here forces the decision instead of silently under-billing us or
        double-billing the user."""
        raise NotImplementedError(
            "outcome unknown for a provider contract error — read may_have_been_charged and "
            "reconcile against the vendor invoice rather than guessing (CCR-M-04)"
        )


__all__ = ["ProviderContractError"]
