"""Provider error taxonomy.

These live here, not in `fakes/`, because the real adapters raise them too. `BalanceExhausted`
started life in `fakes` and the MiniMax adapter had to import a production exception from a
module named `fakes` — which reads as a mistake at every call site and invites someone to
define a second, incompatible one that the orchestrator's `except` clause then misses.
Raised by S5 (CCR-M-03) and independently by S6 (provider-error-taxonomy).

WHY THE TAXONOMY IS A CONTRACT AND NOT AN IMPLEMENTATION DETAIL

Every branch below changes a **billing** decision (`docs/06 §5.2`), so two sections disagreeing
about which error occurred is a money bug, not a tidiness bug:

| Outcome | Vendor billed us? | Correct response |
|---|---|---|
| 402 `insufficient_balance_error (1008)` | no | **pause the whole job** — with chaining,
  a mid-chain stop strands every later clip |
| Provider API error (4xx/5xx) | no | retry |
| Invalid payload (our compiler bug) | no | do NOT retry — an identical request fails identically |
| Download hung after success | **yes, once** | **re-fetch, never regenerate** |

The two failure modes that cost real money if confused:
  * a 402 misfiled as an API error retries the chain one clip at a time instead of pausing it;
  * a download hang misfiled as an API error triggers a **regeneration**, charging the user a
    second time for a video already sitting on the vendor's server.

Callers branch on `.kind` (data) rather than on `isinstance` chains, so a provider that grows a
new failure mode does not require every consumer to grow a new `except` clause.
"""

from __future__ import annotations

from .enums import FailureKind


class ProviderError(RuntimeError):
    """Base for every provider-side failure. Carries the `FailureKind` so callers branch on
    data rather than on the exception class."""

    kind: FailureKind = FailureKind.API_ERROR

    def __init__(self, message: str = "", *, kind: FailureKind | None = None) -> None:
        super().__init__(message)
        if kind is not None:
            self.kind = kind

    @property
    def vendor_charged(self) -> bool:
        """Whether the vendor billed us for this attempt — which, under full pass-through,
        is exactly whether the user is billed (`docs/06 §5.2`)."""
        return self.kind is FailureKind.DOWNLOAD


class BalanceExhausted(ProviderError):
    """HTTP 402 `insufficient_balance_error (1008)`.

    Nothing is charged, and the whole job must PAUSE rather than fail dirty: with chaining, a
    mid-chain stop strands every clip after it, because each one's first frame is the previous
    clip's real extracted last frame. AC-M1-07 tests exactly this.
    """

    kind = FailureKind.BALANCE


class ProviderApiError(ProviderError):
    """A transport or 4xx/5xx failure with no generation produced. Retryable."""

    kind = FailureKind.API_ERROR


class InvalidPayload(ProviderError):
    """The provider rejected our request as malformed — our bug, not a transient one.

    Explicitly NOT retryable: an identical request fails identically, so a retry loop here
    burns wall-clock and hides a compiler defect behind an apparent outage.
    """

    kind = FailureKind.INVALID_PAYLOAD


class TaskStalled(ProviderError):
    """Ran with no `updated_at_external` change past the stall threshold.

    The reference case sat RUNNING for 47 minutes while siblings finished in ~3. Whether this
    ends up billed depends on what the stall handler does next: cancel works on `queued` only,
    so racing a resubmit against an uncancellable `running` task is one of the two cases where
    we absorb the duplicate ourselves (`docs/06 §5.2`).
    """

    kind = FailureKind.STALLED


class DownloadStalled(ProviderError, TimeoutError):
    """A fetch that stopped making progress while the task had already succeeded.

    Also a `TimeoutError`, deliberately and permanently. This class replaced
    `fakes.FakeDownloadHang`, which WAS a TimeoutError, and consumers catch it as one — a
    download that stops being recognised as a timeout escapes its handler and surfaces as an
    unhandled error instead of triggering the re-fetch. Removing `TimeoutError` from these bases
    is a breaking change no matter how additive it looks.

    The reference failure was an un-timed-out `urlretrieve` frozen forever at exactly 262144
    bytes. **The video existed server-side the whole time**, so the correct response is to
    resume the download; regenerating pays twice for one clip.
    """

    kind = FailureKind.DOWNLOAD


#: Kinds that must never be retried by resubmitting the same request.
NON_RETRYABLE: frozenset[FailureKind] = frozenset(
    {FailureKind.INVALID_PAYLOAD, FailureKind.BALANCE}
)

#: Kinds where the artifact already exists and must be re-fetched, never regenerated.
REFETCH_NOT_REGENERATE: frozenset[FailureKind] = frozenset({FailureKind.DOWNLOAD})


__all__ = [
    "NON_RETRYABLE",
    "REFETCH_NOT_REGENERATE",
    "BalanceExhausted",
    "DownloadStalled",
    "InvalidPayload",
    "ProviderApiError",
    "ProviderError",
    "TaskStalled",
]
