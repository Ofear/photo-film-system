# CCR · `openapi.yaml` — the quote has no basis, and a clip has no price

**Filed by:** S10 (Web App)
**Date:** 2026-08-19
**Target:** `openapi.yaml` (owned by S1 — **not edited by S10**, per `docs/08 §1`)
**Status:** **RESOLVED** — all of §1, §2 and §3 accepted and applied.
§1: the four additive `quote` fields, taken rather than the `?retry_budget_per_clip=` query
S10 preferred — the query is the better long-term answer but it makes the server re-quote on
every selector change, and the echoed cap plus `retry_factor` already let the client recompute
*and say that it did*, which is the part that protects the user. §2: `duration_s` and
`resolution` on `ClipStatus`. §3: **both notes acted on, though only one was a request** —
the V12 contradiction was S1's stale description, not a domain bug (`OVERRIDABLE` in
`rules.py` has carried V12 since the planner CCR), so the HTTP text is corrected and S10's UI
should now offer the override; and `Violation.clip_id` was added despite S10 explicitly not
requesting it, because "correct on every message S4 and S7 currently produce" is a property of
today's wording, not a rule — first-id-wins misattributes
"clip_15 repeats a family within 3 clips of clip_14" to the wrong row the moment anyone
rephrases it, and one optional field is cheaper than that latent bug.
§4 adopted as **AC-M2-13** and **AC-M2-14**.

**S10: delete the `basis: "recomputed_locally"` fallback's *need* only when a server actually
populates these fields — the label itself should stay. Drop the `message` substring join in
favour of `Violation.clip_id`, and regenerate the client.**

**S10 follow-up — DONE** (`web/`, 228 tests passing):

- Client regenerated: **17 operations**. Generator re-run is byte-identical on a no-op.
- `basis` label **kept**. Recomputation is now *faithful* rather than merely plausible: it uses the
  server's own `retry_factor` and `resolution` instead of assuming the measured defaults, and it
  adopts the server's `retry_budget_per_clip` as the default cap rather than assuming 2. Tested
  against a quote declaring a non-default factor (2.2) and a 2K resolution.
- The `ClipStatus` pricing join is **deleted**. `joinClipPlans` remains, reframed: it is no longer a
  workaround but an ordinary join for the display fields `ClipStatus` correctly does not carry — the
  beat line, device family and ordinal, which belong to the *plan* rather than to an attempt. The
  attempt's own `duration_s`/`resolution` now win over the plan's, so a clip regenerated at a
  different resolution is priced by what it actually ran at.
- The `Violation.message` substring join is **deleted** — `groupViolations` reads `clip_id` only.
  A finding whose `clip_id` is absent, or names a clip this route does not contain, is now surfaced
  as **film-level** above the table rather than guessed onto a row or dropped; a blocking one still
  blocks approval. Pinned by a test where route order *and* message order both disagree with
  `clip_id`.
- **V12 now gets an override box.** `OVERRIDABLE_RULES` is `["V5","V7","V9","V12"]`, and a V12
  finding is in the mock fixture so the box is actually exercised.

---

## Summary

`docs/06 §5.2 ①` makes pre-disclosure a requirement, not a nicety:

> **Attempts must be pre-disclosed and capped, never silently spent.** Every auto-retry now
> spends the user's money, and pre-disclosure is their only protection.

Two responses in the contract cannot support that requirement as written. In both cases the
*number the user must see before committing* is not derivable from the response that is supposed
to carry it.

---

## 1. `Storyboard.quote` does not say what produced it

**What's wrong.** The quote is:

```yaml
quote:
  expected_credits: { type: integer }
  ceiling_credits: { type: integer, description: at the approved attempt cap }
  currency_estimate: { type: string }
```

`ceiling_credits` is documented as "at the approved attempt cap" — but at `GET` time **no cap has
been approved yet.** The user chooses `retry_budget_per_clip` (1..3) as part of the very same Gate B
interaction, and `docs/06 §5.2 ①` says they must choose it explicitly rather than have it
defaulted. The ceiling is a function of that choice: at a cap of 1 the reference route ceilings at
123 credits, at 3 it ceilings at 369. A single scalar cannot be the figure printed next to a
selector that changes it.

Nor is the expectation reproducible. `expected_credits` folds in "historical retry factor for those
device families" (`docs/06 §5.2`), and the client cannot tell whether it got 1.6, a per-family
figure, or something else — so it cannot say *why* the number is what it is, and cannot detect that
the quote and the cap have drifted apart.

There is also no resolution on the quote, while `POST /jobs` takes `draft: boolean` and the two
resolutions differ by the 1.6× credit multiplier (`docs/06 §5.1`). A quote that might be 768P or
might be 2K is a 60% error bar on the only number the user is asked to agree to.

**Minimal change.** Four additive fields on `quote`:

```yaml
quote:
  properties:
    expected_credits: { type: integer }
    ceiling_credits: { type: integer }
    currency_estimate: { type: string }
    retry_budget_per_clip:
      type: integer
      description: The cap these two figures assume. The client re-quotes for any other cap.
    retry_factor:
      type: number
      description: The historical retry factor folded into expected_credits.
    resolution:
      type: string
      enum: [768p, 2k]
      description: Which credit multiplier the figures use.
    per_clip:
      type: array
      description: Per-clip breakdown, so a long clip's contribution is visible.
      items:
        type: object
        properties:
          clip_id: { type: string }
          credits_per_attempt: { type: integer }
          ceiling_credits: { type: integer }
```

Optionally, `GET /storyboard` could accept `?retry_budget_per_clip=` so the server quotes the
selected cap authoritatively. That is the better fix; the fields above are the smaller one.

**What S10 does meanwhile.** `adapter.js::quoteForGateB` uses the server's figures when the cap is
the default, and recomputes from `route[].duration_s` for any other cap — labelling which happened
(`basis: "server" | "recomputed_locally"`) and printing that label on the screen. A quote the
client invented while implying it was the server's would be worse than either option.

**Delete when:** `quote` declares the basis, or `getStoryboard` accepts a cap.

---

## 2. `ClipStatus` has no duration, so the regenerate dialog cannot state a cost

**What's wrong.** `POST /jobs/{jobId}/clips/{clipId}/regenerate` is explicitly a charged action —
the summary says so: *"Regenerate one clip (charged — this is taste, not a defect)"*. It can return
402. The dialog that asks the user to confirm it must therefore state the price first.

But `ClipStatus`, the only clip representation in the `Job` payload, is:

```yaml
clip_id, status, attempt, preview_url, contact_sheet_url, qc
```

No `duration_s`, no resolution. Credits are `duration_s × credit_multiplier(model, resolution)`, so
from the job response alone the cost of regenerating a clip is **not computable**. The information
exists only on `ClipPlan` inside the Gate B storyboard — a different endpoint, for a project that may
have been re-planned since.

`Escalation.options[].credit_cost` does carry a price, which is right and is what the escalation flow
uses. But that only covers the two suggested alternatives. A user regenerating an *accepted* clip
because they simply prefer something else — the "taste" case the endpoint names — gets no priced
option at all.

**Minimal change.** Two additive fields on `ClipStatus`:

```yaml
ClipStatus:
  properties:
    duration_s: { type: integer, description: generation length, for pricing an attempt }
    resolution: { type: string, enum: [768p, 2k], description: what this attempt was generated at }
```

**What S10 does meanwhile.** `adapter.js::joinClipPlans` joins `Job.clips` to
`Storyboard.route` by `clip_id` to recover `duration_s`. When no plan is found the dialog shows
*"Cost not quoted for this option — ask before choosing"* and the confirm button is **disabled**,
rather than defaulting to a guessed figure. A regeneration confirmed against an invented price is
the exact failure `docs/06 §5.2 ①` exists to prevent.

**Delete when:** `ClipStatus` carries `duration_s` and `resolution`.

---

## 3. Two notes, no change requested

* **`V12` is overridable in the contracts package but not in the HTTP contract.**
  `openapi.yaml` says *"Only V5/V7/V9 are overridable; anything else is rejected with 422"*, while
  `pfs_contracts.validation.rules` has `OVERRIDABLE = {"V5", "V7", "V9", "V12"}`. S10 follows the
  HTTP contract (offers an override box for V5/V7/V9 only), so a V12 finding presents as a hard stop
  in the UI. If V12 is genuinely overridable, the HTTP description is stale and the UI is needlessly
  refusing a legal action; if it is not, the domain constant is wrong. Flagging rather than picking —
  it is not S10's call which one is right.

* **`Violation` has no `clip_id`.** Gate B has to attribute each finding to a clip to render it on
  the right row, and the only available join is substring-matching the clip id out of `message`.
  S10 does that, taking the id mentioned *first* in the text as the subject (matching by route order
  attributes "clip_15 repeats … within 3 clips of clip_14" to clip_14, which is wrong). A
  `clip_id: { type: string }` on `Violation` would remove the guesswork, but the current behaviour is
  correct on every message S4 and S7 actually produce, so no change is requested.

---

## 4. Requested additions to `docs/10-ACCEPTANCE-CRITERIA.md`

S10 may not edit `docs/*.md` outside `docs/ccr/`, so these are proposed for the docs owner. Both are
implemented and tested in `web/tests/`.

| Proposed ID | Criterion | Test |
|---|---|---|
| AC-M2-13 | The Gate B ceiling shown to the user changes with the attempt cap they select, and the screen states whether the figure is the server's or was recomputed client-side | `web/tests/clips-and-adapter.test.ts`, `web/tests/screens.test.ts` |
| AC-M2-14 | No charged action can be confirmed without its credit cost shown first: the regenerate dialog's confirm button names the amount, and is disabled when the cost is unknown | `web/tests/screens.test.ts` |
