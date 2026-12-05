# PFS — Roadmap, Risks & Open Decisions

---

## 1. Milestones

### M0 — Design (current, complete)

This document set. **Exit:** human review of `02-INTERFACES.md` in particular — it's the artifact twelve
teams inherit.

### M1 — Contracts + pipeline that reproduces the reference film

Scope: S1 contracts, then Wave 1 sections, ending with a **CLI** that takes a photo folder + a track and
produces an assembled film. No auth, no billing, no web app.

**Exit criteria: `10-ACCEPTANCE-CRITERIA.md` §3 (AC-M1-01 … AC-M1-12).** Maintained there, not duplicated
here — two copies of a criterion means one of them is wrong.

The one that matters most is **AC-M1-08**: assembled output needs *no* per-clip repair in an editor. It's
the original complaint verbatim — *"those tiny things make the work longer and not just put one after
another and play."* Every other criterion can pass while the product still fails if that one doesn't.

### M2 — Product shell

Web app, auth, tenants, credits + subscriptions, Gate A and Gate B screens, job progress with per-clip
previews, per-clip regeneration, delivery + editor export, operator UI, core dashboards.

**Exit:** `10 §4` (AC-M2-01 … AC-M2-09).

### M3 — Differentiation

Multi-model routing with credit awareness, accepted-take reuse as style reference, ledger-driven device
selection, policy-pack editor, templates, drift detection, BI star schema.

**Exit:** `10 §5` (AC-M3-01 … AC-M3-04). AC-M3-01 — first-attempt pass rate improving as the ledger grows —
is the thesis test: it's the difference between a product and a wrapper.

---

## 2. Risks

| Risk | Severity | Mitigation | Residual |
|---|---|---|---|
| **Curation tone failure** — a memorial photo in a celebration film | **critical** | conservative exclusion + mandatory Gate A; never ship unattended | accepted: human gate stays permanently |
| **Model drift** — provider changes the model behind a stable name | high | Prompt Ledger drift detection; golden-verdict suite; pinned model IDs where offered | real; detection is the only defence |
| **Quality thesis doesn't generalise** beyond this photo set/domain | high | M1 exit criterion 5 tests a *fresh* set; the occluder rule is physical, not domain-specific | moderate |
| **Retry cost blowout** | high | per-clip and per-project ceilings; retry factor monitored weekly; repair-rule success tracked | manageable |
| **Chain break mid-run** | medium | step-level resumability, chain-frame checkpoints, pre-flight credit reservation | low after M1 |
| **Privacy/consent complaint** | high | `05` in full; invariants non-configurable | legal review needed before public launch |
| **Model vendor policy change** (bans real-face inputs) | high | router abstraction lets you switch; but the whole product depends on real faces working | **existential — validate ToS per provider now** |
| **Audio seams** | medium | ambience normalization in assembly; don't rely on a music bed always existing | moderate |
| **"It looks like a slideshow"** | high | occluder rule + variety enforcement + freeze detection, all three mechanically gated | low — these are measurable, so they can be CI'd |
| **Parallel agent build produces an unintegrable pile** | medium | `08` in full: frozen contracts, ownership map, fakes, contract-change protocol, review agent | manageable if S1 is right |

The two worth acting on before writing code are the model-vendor ToS question (does the provider permit
generating video of real identifiable people from user-supplied photos? — the answer gates the entire
business) and the `last_frame` capability check on any alternative provider (`06 §3`).

---

## 3. Open decisions

| # | Decision | Recommendation | Blocks |
|---|---|---|---|
| 1 | Cloud provider | choose on org fit, **not** credits — infra is ~0.2% of unit cost | M1 deploy (not M1 code) |
| 2 | Second video model | validate one credit-funded option for `last_frame` support + ToS, in parallel with M1 | M3 |
| 3 | Orchestration engine | Postgres + Arq now; Temporal only when concurrency demands it | S6 start |
| 4 | Unattended films | **never** — Gate A stays mandatory | S3/S11 design |
| 5 | ~~What the meter counts~~ | **DECIDED: every attempt (Kling-style), full pass-through** — if the vendor charges us, the user is charged. Margin per generation becomes deterministic; quote accuracy and caps become the risk surface | resolved |
| 6 | BYO model key | support at enterprise tier — likely required for privacy-sensitive buyers | M3 |
| ~~7~~ | ~~Target segment~~ | **DECIDED (owner, 2026-08-20): both, in parallel.** One product, two tiers — the corporate surface is already built and the consumer tier is a cheaper film shape on the same machine. See §3a | resolved |

### 3a. Decision 7, as settled: both segments, in parallel

The owner chose both rather than one. Nothing already built is wasted — the compliance surface
(policy packs, rights attestation, gate reviews, brand assets) is the corporate tier and stays as
is.

**The one thing this forces, stated plainly rather than discovered later:** $35–40 per film is
invisible to a comms budget and fatal to a private buyer, and generation is ~95% of unit cost. So a
consumer tier is not a pricing exercise, it is a **cheaper film shape**. Four levers were named
here without being costed: fewer clips, `768P` instead of `2K`, `retry_budget_per_clip = 1`, and
reusing device families instead of varying them. **They are costed in `§3b` — read that instead.**
Two of the four turned out not to be levers.

**Not yet decided, and it does not block M1:** whether the consumer tier is the same web app with a
simpler path or a separate front end. Both tiers share every section behind the API either way.

---

### 3b. The consumer film shape, costed

Every figure below is produced by the product's own code, not by re-deriving arithmetic from prose.
Shapes are planned with `FilmPlanner.plan()` (`src/pfs_planning/planner.py`) against the
`reference_photos` corpus in `tests/planning/conftest.py`, then priced with
`src/pfs_api/billing/pricing.py` and `Capabilities.cost()` /
`Capabilities.credit_multiplier()` (`src/pfs_contracts/domain/capabilities.py:73–90`). Vendor
inputs come from `MINIMAX_H3` in that same file, **not** from `06 §1`:

| Constant | Value | Source |
|---|---|---|
| `price_per_second` | `{"768P": 0.08, "2K": 0.13}` | `capabilities.py:132` |
| `duration_range` | `(4, 15)` | `capabilities.py:121` |
| `resolutions` | `("768P", "2K")` — `1080P` is rejected by the vendor | `capabilities.py:120` |
| `credit_multiplier("2K")` | **1.625**, not the 1.6 `06 §5.1` writes | derived from the two prices; see `pricing.py:13–15` |
| `DEFAULT_RETRY_FACTOR` | 1.6 | `pricing.py:32` |
| Sell price per credit | $0.325 (top of the $0.24–0.325 band) | `pricing.py:119–126` |

**Baseline check first.** Planning 24 photos at `target_runtime_s=166.0` reproduces the reference
film's shape — 23 clips, 166s, five 8s clips then eighteen 7s — and `Capabilities.cost("2K", 166)` gives
**$21.58** first-pass, against the $21.65 "ideal" in `06 §1`. The modelled numbers below are
therefore anchored in the same arithmetic that measured the real film.

| # | Shape | Clips × dur | Gen. s | Res | Cap | COGS 1st pass | COGS @1.6 retry | COGS @cap | Credits (1st / exp / ceil) | Sell @ceiling |
|---|---|---|---|---|---|---|---|---|---|---|
| **A** | reference film | 23 × ~7s | 166 | 2K | 2 | $21.58 | **$34.53** | $43.16 | 281 / 450 / 562 | ~$182.65 |
| A′ | reference, cap 3 | 23 × ~7s | 166 | 2K | 3 | $21.58 | $34.53 | $64.74 | 281 / 450 / 843 | ~$273.98 |
| B | 60s, full quality | 12 × 5s | 60 | 2K | 2 | $7.80 | $12.48 | $15.60 | 108 / 173 / 216 | ~$70.20 |
| C | 60s, draft res | 12 × 5s | 60 | 768P | 2 | $4.80 | $7.68 | $9.60 | 60 / 96 / 120 | ~$39.00 |
| D | 60s, one attempt | 12 × 5s | 60 | 768P | 1 | $4.80 | — | **$4.80** | 60 / 96 / 60 | ~$19.50 |
| E | 45s, one attempt | 9 × 5s | 45 | 768P | 1 | $3.60 | — | **$3.60** | 45 / 72 / 45 | ~$14.62 |
| **F** | **40s, one attempt** | **8 × 5s** | **40** | **768P** | **1** | **$3.20** | — | **$3.20** | 40 / 64 / 40 | **~$13.00** |
| G | 32s, minimum clip | 8 × 4s | 32 | 768P | 1 | $2.56 | — | $2.56 | 32 / 52 / 32 | ~$10.40 |
| H | 40s, 2K, one attempt | 8 × 5s | 40 | 2K | 1 | $5.20 | — | $5.20 | 72 / 116 / 72 | ~$23.40 |

Rows A–F were planned end to end (24/13/13/13/10/9 photos at 166/60/60/60/45/40s targets); every
one came back with **zero advisories** and no hard cuts, i.e. these are shapes the planner can
actually emit, not spreadsheet rows. G and H reprice a planned clip count at a different duration or
resolution rather than being replanned.

**⚠️ A defect this exercise surfaced, not a modelling artefact.** At `retry_budget_per_clip = 1`
the *expected* quote exceeds the *ceiling* the user authorises against — shape F expects 64 credits
and ceilings at 40. `expected_credits()` (`pricing.py:67`) takes `retry_factor` but not the cap, so
it quotes 1.6 attempts per clip on a film that is contractually allowed one. Gate B would show a
number above its own ceiling. Since the consumer tier's whole shape is `cap = 1`, this needs fixing
before that tier ships. It is an S9 defect rather than a design question, so it is **reported here
and not patched** — this section changed no code. The likely fix is for `expected_credits()` to take
the cap and return `min(expected, ceiling)`.

#### 1. The cheapest shape that is still this product

**Shape F: 8 clips × 5s = 40s, 768P, one attempt per clip.**

The floor is set by variety, not by cost. Two constants, both in
`src/pfs_contracts/validation/rules.py:45–46`: `VARIETY_WINDOW = 3` and
`MAX_FAMILY_SHARE = 0.35`.

- `VARIETY_WINDOW = 3` means a family may not recur within three clips (`rules.py:270–275`), so a
  legal film needs **at least 4 distinct families in rotation, at any length**. That number does
  not move with runtime.
- The selectable pool is **7 families** — six with at least one non-banned device row, plus
  `TEMPORAL` for a deliberate hard cut (`devices.py:262`). `PARTICLE` and `EFFECT` are banned by
  the contract. So 7 against a requirement of 4: headroom, and it is length-independent.
- Below 8 clips the film stops being able to carry the four-family rotation *and* an arc: at 4
  clips each family appears exactly once and the share test is inert entirely (`variety.py:74–76`,
  `rules.py:276` — it only engages from the 5th clip). 8 clips is the shortest length where the
  rotation repeats at all, which is what makes it read as a film rather than four joins.

**Does fewer clips make the 35% share cap easier or harder? Neither, and that is the answer that
matters.** Simulating `VarietyTracker.allows()` for the maximum times one family can legally appear
in an N-clip film:

| N clips | max per family | as a share | min distinct families |
|---|---|---|---|
| 4 | 1 | 25% | 4 (share test inert) |
| 8 | 2 | 25% | 4 |
| 9 | 3 | 33% | 3 |
| 12 | 3 | 25% | 4 |
| 16 | 4 | 25% | 4 |
| 23 | 6 | 26% | 4 |

The effective ceiling sits at 25–33% at every product-relevant length — it never reaches the
nominal 35%, because counts are integers, and it does not trend with N. And the minimum distinct
families is **4 at every length**, set by the window, never by the share cap. So the share cap is
not the binding rule at any length, and shortening the film neither loosens nor tightens it in a
way a planner would notice. Confirmed against real plans: max family share came out 25% at 8 clips,
25% at 12, 26% at 23.

**Therefore lever 4 is not needed** — and the reason is stronger than "it's a trap". Two findings:

1. **It saves exactly $0.** `Capabilities.cost(resolution, duration_s)` (`capabilities.py:73–78`)
   has no term for device, family or occluder, and `ClipPricing` carries only `clip_id`,
   `duration_s`, `resolution` — *"whatever the planner decides about devices and occluders is
   invisible here"* (`pricing.py:41–44`). A repeated family generates the same seconds at the same
   price. Reusing families is not a cheap lever; it is not a lever.
2. **It is not tier-configurable, and `§3a` was wrong to imply it could be.** `PolicyPack`
   (`domain/policy.py:132–164`) has no variety field; `_v7` reads the two module constants
   directly. Making V7 tier-dependent is a **contract change against S1-owned code**, i.e. a CCR
   per `08 §1` — not a plan flag. Spending a contract change to save $0 is the whole argument
   against it.

**What actually threatens the consumer tier is the corpus, not the clip count.** The device library
selects on what the two photos contain (`satisfied_requirements`, `devices.py:322`), and a private
buyer's photos are not a dairy plant. Planning the same lengths against progressively sparser object
sets:

| Corpus | Families available (+ hard cut) | 8 clips | 12 clips | 23 clips |
|---|---|---|---|---|
| reference-like (7 objects) | 6 (+1) | 0 cuts, 0 advisories, max 25% | 0 / 0 / 25% | 0 / 0 / 26% |
| family party (cake, doorway, glass) | 5 (+1) | 0 cuts, 0 advisories, max 25% | 0 / 0 / 25% | 0 / 0 / 26% |
| outdoor day out (sky, bag) | 4 (+1) | 1 cut (12%), 0 advisories | 3 cuts (25%), 0 advisories | 3 cuts (13%), 0 advisories |
| people only, no objects | 2 (+1) | 2 cuts, **4 of 8 clips carry advisories**, max share **62%** | 3 cuts, 6 of 12, **58%** | 6 cuts, 14 of 23, **65%** |

**And there is a second corpus axis that is worse, and it is the one a private buyer is most likely
to trip.** The table above holds *people* constant (the same pair recurs in every photo). Rerunning
it with a different pair of guests per photo — an entirely ordinary family album — makes every join
an identity change, and V8 then narrows selection to the two identity-safe families:

| Corpus (3 objects throughout) | 8 clips | 12 clips | 23 clips |
|---|---|---|---|
| people recur across photos | 0 cuts, 0 advisories, max 25% | 0 / 0 / 25% | 0 / 0 / 26% |
| a different pair per photo | 2 cuts, **4 of 8 advisory**, max **62%** | 3 cuts, 6 of 12, **58%** | 6 cuts, 14 of 23, **65%** |

Those are the same numbers as the people-only row above, because both collapse to a 2-family pool
by different routes — objects cannot help once V8 has narrowed the families. This is the **already-open
CCR** `docs/ccr/planning-identity-change-routes-are-unplannable.md`, not a new finding, and
`HANDOFF.md §3` states the general rule from an earlier measurement: *"Two facts decide whether the
planner can route a corpus, and photo count is neither"* — how many requirements a pair satisfies,
and whether consecutive photos share people. **That is independent corroboration of the central
conclusion here: shortening the film is a cost lever and not a plannability lever.** It also means
the open CCR is on the consumer tier's critical path in a way it is not on the corporate tier's,
where a curated single-event set naturally has recurring colleagues.

A family-party corpus plans clean at 40s. A people-only corpus breaks V7 at *every* length —
shortening the film does not help (50% of clips carry advisories at 8 clips vs 61% at 23). So the
consumer tier's real requirement is a **Gate A check that the curated set supports ≥4 device
families**, before any spend. No criterion covers that today: the nearest is **AC-M2-20**, which
asserts the *planned route* uses ≥4 families on the reference corpus — a property of the plan, not a
precondition on the buyer's photos, and it is exactly the assumption a phone-camera corpus breaks.
Minting the criterion is left to whoever owns the consumer tier's milestone placement rather than
invented here. That check is a more
useful piece of work than relaxing V7, and it is the honest form of the same worry: relaxing
variety would not deliver a cheap film, it would deliver a slideshow from a corpus that was never
going to carry one.

#### 2. What shape F costs, and whether anyone would pay it

- **COGS: $3.20** in model spend (`Capabilities.cost("768P", 40)`), plus ~$0.05–0.10 infrastructure
  (`06 §2`) — call it **~$3.30**, against **$34.53** for the reference film. A **10.5× reduction**.
- **Price:** 40 credits at the ceiling. At the `06 §5.1` sell band that is **$9.60–13.00**
  (`currency_estimate` uses the top: ~$13.00). Gross margin ~66–75%, which is the 3–4× multiple the
  pricing model already assumes — the consumer tier does not need a different margin structure,
  only a different film.
- **Plausible?** A $10–13 one-off for a 40-second film of your own photos is an ordinary consumer
  price point, and unlike the corporate quote it can be stated as a flat price because at `cap = 1`
  the ceiling *is* the quote — no attempt-meter variance to explain to a private buyer. That
  property is worth more than the dollars: `06 §5.2 ①` requires pre-disclosure of a range, and a
  range is a much harder sell to a consumer than to a comms budget.
- **What we cannot claim:** whether $13 clears customer-acquisition cost. Nothing in this repo
  measures CAC, conversion from the free Gate B preview, or willingness to pay. The unit economics
  work; the *business* at that price is unverified and this section does not pretend otherwise.

#### 3. Which levers matter

Measured against baseline A ($34.53 expected COGS):

| Lever | Multiplier on COGS | Verdict |
|---|---|---|
| **Fewer clips** (166s → 40s generated) | **×0.24** | dominant. Cost is linear in generated seconds and nothing else; this lever alone does three quarters of the work |
| **`768P` instead of `2K`** ($0.13 → $0.08/s) | **×0.62** | real and second-largest. Costs Hebrew/on-image text: `text_needs_max_res=True`, *"Hebrew garbles at 768P, renders correctly at 2K"* (`capabilities.py:128`). **And it is all-or-nothing:** `has_on_image_text` is a request-level flag, computed once at `planner.py:384` and applied to every clip, so a single title card pushes the whole film to 2K — shape F → shape H, $3.20 → $5.20. A consumer tier that wants name/date cards must render them in assembly rather than in-model, or it forfeits this lever entirely |
| **`retry_budget_per_clip = 1`** (1.6 → 1.0 attempts) | **×0.62** expected; ×0.5 on the ceiling | real, and its bigger value is that a flat quote becomes possible. The cost is quality: no auto-repair, so a rejected clip either ships or escalates to the user |
| **Reuse device families** | **×1.00** | **not a lever.** Zero dollars, and it would cost a contract change to enable. Drop it |

The three real levers compose to ×0.093 (0.24 × 0.62 × 0.62), which is the $34.53 → $3.20 gap.

**One genuinely uncosted channel, flagged rather than filled.** Device choice can reach cost
*indirectly*, through pass rate: the router divides price by `ctx.ledger.pass_rate(model.id,
spec.device_family)` (`06 §4`), and device risk scores span 0 (`whip_pan`,
`locked_element_wipe`) to 7 (`scale_warp`) in `devices.py`. A film built only from risk-0 devices
should retry less and therefore cost less. How much less is **not derivable from this repo** — there
is no ledger yet, and `DEFAULT_RETRY_FACTOR = 1.6` is a single film-wide measurement with no
per-family breakdown. What would settle it: per-device-family first-attempt pass rates from M1 runs
(`07 §3.2` already specifies the collection). Until then, biasing the consumer tier toward low-risk
devices is a defensible guess and must not be quoted as a saving.

---

## 3c. Parked — revisit before public launch, not before M1

| Item | Why parked | Who answers it |
|---|---|---|
| Does MiniMax's "failures are not deducted" rule apply to **pay-as-you-go**, not just the points/package path? | documented for packages only (`06 §5.2`); our own 402 evidence is consistent; worst case is a small absorbed cost | MiniMax support, one email |
| What happens to an abandoned **`running`** task — charged or not? | affects only the rare stall-race path, which we already absorb rather than bill | MiniMax support, same email |
| Per-task cost from the provider's own accounting (for invoice reconciliation) | needed for billing accuracy at volume, not for correctness at M1 | provider API docs |

Design already handles all three pessimistically (assume charged, absorb the duplicate), so confirmation
can only make the numbers better.

## 4. What is deliberately not designed yet

Honest gaps, so nobody assumes coverage:

- **Music-driven editing.** The beat grid is specified (`01 ⑤`) but never validated — in the reference
  project the user added the song manually in their own editor, so cut-to-beat is **unproven**. It's the
  most visible "wow" feature and the biggest unknown in the plan.
- **Opening bumpers / end cards as templates.** The reference film's MGM-parody cow bumper and logo end
  card were bespoke. Templating them is obvious product surface and entirely unspecified.
- **Multi-language text.** Hebrew works at 2K; Latin needs CAPITALS. Nothing else is tested.
- **Vertical/square output.** The whole anchor pipeline assumes one ratio per film; social formats need
  either a second pass or ratio-aware framing from the start.
- **Collaboration** (multiple reviewers on Gate A/B) — plausible enterprise need, not designed.
- **Cost forecasting shown to users pre-generation.** Needs the ledger's historical retry factor per
  device family, so it lands in M3.
