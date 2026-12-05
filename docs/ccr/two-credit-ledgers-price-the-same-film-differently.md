# CCR — two credit engines, two units, two prices for the same clip

**Filed by:** S13 · Pipeline (the composition root)
**Against:** `src/pfs_api/billing/` (S9) and `src/pfs_orchestrator/ledger.py` (S6)
**Status:** OPEN, and it is a **decision, not a wiring detail** — which is why `build_runtime`
takes `ledger` with no default rather than choosing one.
**Kind:** money. Read this before wiring `Container.launcher`.

## The seam

`POST /jobs` authorises the film and takes the first segment's reservation through
`CreditService.authorize_and_reserve`, then hands the orchestrator a `LaunchRequest` carrying the
`reservation_id`. The orchestrator then reserves per segment itself, through its own
`CreditLedger` port, and consumes per generation.

Nothing joins the two. `LaunchRequest.reservation_id` is never read by anything in S6 — its
`handle_reserve` looks for an existing open reservation *in its own ledger* and, finding none,
makes one. So a launcher handed a fresh `InMemoryCreditLedger` runs a real film against imaginary
credits while the tenant's actual reservation sits open and unconsumed until it expires.

That is why `pfs_pipeline.compose.build_runtime` refuses to default `ledger`. Whoever owns the
tenant's balance has to pass it, and today there is nothing to pass that is both real and
compatible.

## Why `CreditService` cannot simply be handed over

`pfs_orchestrator.ledger.CreditLedger` is `runtime_checkable`, and `CreditService` fails it —
every method differs in name, signature or unit:

| `CreditLedger` (S6) | `CreditService` (S9) |
|---|---|
| `reserve(*, tenant_id, job_id, segment_id, credits_mc, now, ttl_s, …)` | `reserve(scope, *, credits, job_id, segment_id, ttl_s, …)` |
| `consume(reservation_id, credits_mc, *, ref_id, now)` | `consume(scope, *, credits, generation_id, reservation_id, …)` |
| `release(reservation_id, *, now)` | `release(scope, reservation_id, *, note)` |
| `record_generation(GenerationRecord)` | `consume(...)` / `record_unbilled_generation(...)` / `absorb_stall_duplicate(...)` |
| `open_reservations(job_id)` | `reservations_for_job(scope, job_id)` |
| `settled_balance_mc` / `available_balance_mc` | `balances(scope)` |
| no scope — one ledger per tenant is implied | `TenantScope` on every call, which is the row-level security |

An adapter is writable (this package is the one allowed to know both names) and it is deliberately
**not** written yet, because two of the mappings are decisions somebody has to make rather than
translate:

### 1. The two engines price a clip differently, and both are on purpose

* S9: `clip_credits` = `math.ceil(duration_s * multiplier)` — **whole credits, rounded up.**
* S6: `clip_credits_mc` = `round(duration_s * multiplier * 1000)` — **milli-credits, rounded to
  the nearest.**

A 7-second 2K clip at multiplier 1.6: S9 quotes **12** credits, S6 charges **11.2**. Per clip, on
a 23-clip film, at the attempt ceiling. The direction is safe — the user is quoted more than they
are charged — but "the quote and the charge disagree by 0.8 credits a clip" is not something an
adapter should decide silently by picking a rounding mode. `docs/06 §5` should say which unit is
canonical, and the other should be derived from it.

### 2. `draft` changes the resolution the price is computed at

S9's pricing takes `draft: bool` and prices a draft at `DRAFT_RESOLUTION`. S6 prices whatever
`Runtime.resolution` says. `LaunchRequest.draft` is on the wire, so the launcher can carry it —
but only if something guarantees the runtime's resolution matches the flag the quote was computed
from. Today `build_runtime` takes the resolution from the plan's own `resolution_hint`, which is
S4's answer to "does this clip carry Hebrew text", not S9's answer to "is this a draft". Two
correct answers to two different questions, and nothing reconciles them.

## Ask

1. Name the canonical credit unit in `docs/06 §5` and derive the other, so one rounding rule
   exists rather than two.
2. Decide who owns the reservation for a segment. Either S9 reserves every segment and S6 adopts
   by `segment_id` (its `handle_reserve` already adopts an existing open reservation, so this is
   nearly free — it needs the segment ids to match, which means the API's
   `first_segment_ceiling` and `SegmentPlan.segment_id` agreeing — today they never can:
   `Quoter.first_segment_ceiling` returns `f"seg{ordinal}"` (`"seg0"`) and
   `compose.translate_plan` mints `f"seg-{ordinal + 1}"` (`"seg-1"`), matching
   `pfs_orchestrator.simulation`), or S6 owns all reservations and the API stops taking one at
   submit.
3. Say whether `draft` or the plan's `resolution_hint` wins when they disagree, since the answer
   decides both the price and whether Hebrew renders.

Once 1-3 are answered, the `CreditLedger` adapter over `CreditService` is a translation and
belongs in `pfs_pipeline`. Before they are answered, writing it means encoding three money
decisions as an implementation detail in a composition root.

## Meanwhile

`build_runtime(ledger=...)` is required and unset by default. Tests pass an
`InMemoryCreditLedger` with an explicit grant. **Nothing in the repo currently charges a real
tenant balance for a real generation**, and the first real generation must not be run through a
launcher wired to an in-memory ledger.
