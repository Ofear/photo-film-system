# CCR — provider error taxonomy lives in `fakes`, so production code cannot import it

**Filed by:** S6 · Orchestration
**Date:** 2026-08-18
**Status:** **RESOLVED** by S1 — `domain/errors.py` now holds the full `ProviderError` hierarchy with `.kind: FailureKind`, plus `NON_RETRYABLE` and `REFETCH_NOT_REGENERATE`. `fakes` raises from it. Delete `src/pfs_orchestrator/errors.py`.

---

## What's wrong

`VideoModel.submit()` has one documented failure mode that changes a **billing** decision, and its
exception type is defined in `pfs_contracts/fakes/__init__.py`:

```python
class BalanceExhausted(RuntimeError):
    """Raised instead of returning a TaskRef. Nothing is charged on 402, and the whole job
    must pause rather than fail dirty..."""

class FakeDownloadHang(TimeoutError):
    ...
```

`docs/06 §5.2` makes the entire billing rule turn on *which* failure occurred:

| Outcome | Vendor billed us? | User charged |
|---|---|---|
| `insufficient_balance_error (1008)` / 402 | no | no — **and pause the whole job** |
| Provider API error (4xx/5xx) | no | no — retry |
| Invalid payload (our compiler bug) | no | no — an identical retry fails identically |
| Download hung / re-fetched | yes, **once** | once — **re-fetch, never regenerate** |

So every consumer of `VideoModel` — this section, and the real MiniMax adapter in S5 — has to
distinguish those four. But the only shared name for the first is in `fakes`, which production code
must not import. The result, if nothing changes, is that S5's adapter invents its own exception, S6
recognises a different one, and the two agree only by luck. A 402 misfiled as an API error retries
the whole chain one clip at a time instead of pausing it; a download hang misfiled as an API error
triggers a **regeneration**, which charges the user a second time for a video already sitting on the
vendor's server (`docs/01 §7`).

## Minimal change (additive, no `CONTRACT_VERSION` bump)

Add a `pfs_contracts/domain/errors.py` holding the provider-error hierarchy, and have `fakes`
raise from it rather than define it:

```python
class ProviderError(RuntimeError):
    """Base. Carries the FailureKind so callers branch on data, not on isinstance chains."""
    kind: FailureKind

class BalanceExhausted(ProviderError):      # kind = FailureKind.BALANCE
class ProviderApiError(ProviderError):      # kind = FailureKind.API_ERROR
class InvalidPayload(ProviderError):        # kind = FailureKind.INVALID_PAYLOAD
class DownloadTimeout(ProviderError, TimeoutError):  # kind = FailureKind.DOWNLOAD
```

Then re-export `BalanceExhausted` and `FakeDownloadHang` from `fakes` for compatibility, so nothing
that already imports them breaks. `FailureKind` already exists in `domain/enums.py`; this only gives
it a matching exception per member.

Suggested companion: document on `VideoModel` which of these each method may raise. A protocol that
states its return type but not its failure modes leaves the most consequential branch in the system
undefined.

## Who's affected

- **S5 (model adapters)** — the main beneficiary; the real MiniMax adapter needs to raise these.
- **S6 (orchestration)** — consumer; now branching on `.kind` (see "Closed out" below).
- **S9 (API/credits)** — needs the same taxonomy to turn a 402 into `402 payment_required` with a
  shortfall.

## Closed out (S6)

`src/pfs_orchestrator/errors.py` is **deleted**. The narrow string match it used
(`insufficient_balance_error`, `1008`, `402`) is gone with it, which is the point: a billing branch
that depended on a provider's error *wording* was the part of this section most likely to be
silently wrong the first time a vendor reworded a message.

What replaced it:

* `handlers.failure_kind_of` reads `ProviderError.kind`. Its only other branches are for exceptions
  that are not provider failures at all — `ValueError` from `ClipSpec` or
  `Capabilities.validate_request` (our own malformed request, so non-retryable) and anything else
  (a handler bug, treated as transient and given the step's normal budget).
* `_submit` branches on `NON_RETRYABLE`; `handle_fetch` branches on `REFETCH_NOT_REGENERATE` and
  stops claiming "the generation already exists server-side" for kinds where that is not true.
* `record_unbilled_generation` now **refuses** a non-absorbed `DOWNLOAD` row, derived from
  `ProviderError.vendor_charged` being true for exactly that kind. Writing a download failure off as
  unbilled would under-report COGS and hand the user a clip that cost us money.

Two notes back to S1, both already reflected in the contract:

1. `DownloadStalled` inheriting `TimeoutError` as well as `ProviderError` is load-bearing and must
   stay. It replaced `fakes.FakeDownloadHang`, which was a `TimeoutError` and is caught as one — a
   download that stops being recognised as a timeout escapes its handler and stops becoming a
   re-fetch, which is one step from a regeneration the user pays for.
2. The `absorbed` case is now **two** cases, not one (`docs/06 §5.2` amended): the stall race on an
   uncancellable `running` task, and a worker killed inside the submit window with an intent
   persisted and no task reference. Same rule underneath — we absorb whenever *our* failure, not the
   user's choice, may have caused a duplicate charge — and in both the row is written with
   `vendor_charged=True, credits_mc=0` so the cost stays visible as margin leakage rather than
   disappearing.
