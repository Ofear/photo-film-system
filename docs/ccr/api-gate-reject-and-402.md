# CCR · `openapi.yaml` — Gate B needs a 402, and both gates need a reject path

**Filed by:** S9 (API, Auth, Entitlements & Credits)
**Date:** 2026-08-18
**Target:** `openapi.yaml` (owned by S1 — **not edited by S9**, per `docs/08 §1`)
**Status:** **RESOLVED** by S1 (efadb9e) — Gate B declares 402; both gates take `reject`/`reason`; `retry_budget_per_clip` no longer schema-required. Acceptance rows AC-M1-07b, AC-M2-06b, AC-M2-10/11/12 added.

---

## 1. `POST /projects/{projectId}/storyboard` cannot return 402, but must

**What's wrong.** `docs/06 §5.0` names Gate B approval as one of the three enforcement points of
the hard paywall:

> | **API — job submission / Gate B approval** | active subscription + `balance ≥ estimate` for the
> whole film, else `402 payment_required` with the shortfall |

and `docs/06 §5.0` again: *"Free access … ends at Gate B."* But the path declares only:

```yaml
responses:
  "200": { description: approved }
  "422": { $ref: "#/components/responses/ValidationError" }
```

A generated client therefore has no typed branch for the response the design requires at exactly
the point where free access ends. `POST /jobs` has the 402; the gate that precedes it does not.

**Minimal change.** One line, additive:

```yaml
  "402": { $ref: "#/components/responses/PaymentRequired" }
```

**Who's affected.** S10 (web) — the Gate B screen needs the top-up prompt on approval, not only on
job submission, and it is generating its client from this document.

**What S9 does meanwhile.** Returns 402 with the contract's own `PaymentRequired` body
(`reason`/`required_credits`/`available_credits`/`shortfall_credits`). A client that already handles
402 on `POST /jobs` handles this one unchanged; only the *typed* declaration is missing.

---

## 2. Neither gate has a reject path

**What's wrong.** `docs/08 §3` gives S9 "gate approve/**reject** endpoints", and AC-M2-03 requires
both gates to be "exercisable, **rejectable**, and resumable after days of pause". The contract has
approve-only bodies for both gates. A user who looks at the curated set and wants different photos,
or looks at the storyboard and wants a different route, has no documented way to say so.

**Minimal change.** Two additive optional fields on the existing request bodies (no new paths, no
breaking change):

```yaml
# POST /projects/{projectId}/curation  and  POST /projects/{projectId}/storyboard
reject: { type: boolean, default: false }
reason: { type: string }
```

and, on `POST /storyboard` only, relaxing `required: [retry_budget_per_clip]` to "required unless
`reject` is true" — a cap has no meaning on a rejection. A client written to the current contract
always sends the field, so the relaxation is backwards-compatible in the direction that matters.

**What S9 does meanwhile.** Both fields are accepted as documented above. `reject` defaults to
false, so a client written strictly to the frozen contract gets identical behaviour. Rejecting Gate
A returns the project to `ingesting`; rejecting Gate B returns it to `planning`. Neither costs
anything — no reservation exists before Gate B is approved, so there is nothing to unwind.

---

## 3. Two smaller notes, no change requested

* **`LedgerEntry.balance_after` is undefined between the two balances.** `docs/03 §1` defines
  `settled` and `available` but does not say which one this field denormalises. S9 stamps the
  **available** balance, documented in `src/pfs_api/billing/ledger.py`: it is the only one of the
  two that moves on every kind of row, and the authorisation-relevant number in a dispute. Flagging
  it so S10 and S12 read the field the same way; no contract text needs to change.
* **`404` and `401` are undeclared on every path.** Unavoidable HTTP basics rather than a contract
  defect. Noted only so a reviewer does not read their absence as intent.

---

## 4. Requested additions to `docs/10-ACCEPTANCE-CRITERIA.md`

The repo rule is that a design decision updates the acceptance criteria **in the same change**
(`CLAUDE.md`, working rules). S9 may not edit `docs/*.md` outside `docs/ccr/`, so the rows are
proposed here for the docs owner to apply. Each is already implemented and tested in `tests/api/`.

| Proposed ID | Criterion | Test |
|---|---|---|
| AC-M2-06b | Free access ends **exactly** at Gate B: every operation up to and including `getStoryboard` succeeds with no subscription and a zero balance, and `approveStoryboard` / `createJob` / `regenerateClip` all return 402 with the shortfall | `tests/api/test_paywall.py` |
| AC-M2-10 | Concurrency is a subscription-tier gate: a submission beyond `plan.max_concurrent_jobs` is refused with a 422 (`plan.concurrency`), not a 402 — the account is entitled, the plan is not | `tests/api/test_plan_limits.py` |
| AC-M2-11 | Every historical ledger row's `balance_after` is reproducible from the rows before it; no sequence of reserve/release/consume/refund/expiry operations makes either fold disagree with the events | `tests/api/test_ledger_property.py` |
| AC-M1-07b | A crashed worker's reservation expires and releases on its own, restoring the tenant's available balance with a `release` row noted `reservation expired` | `tests/api/test_paths_jobs.py`, `test_credit_service.py` |

One clarification rather than a new row: **AC-M2-05** ("concurrent generation cannot oversell") is
proven at two levels — racing `CreditService.reserve` and racing `POST /jobs` — because a route can
reintroduce the gap the service closed by checking and reserving in two calls.
