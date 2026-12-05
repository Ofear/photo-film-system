# PFS — Unit Economics, Cloud Credits & Pricing

---

## 1. Measured unit cost (real numbers from the reference film)

| Item | Value |
|---|---|
| Finished runtime | 166.5s (2:46.5) |
| Clips shipped | 23 |
| Generations actually run | ~35 |
| Rejects/retries | 12 |
| **Retry factor** | **~1.5–1.8×** |
| List price (MiniMax H3, 2K) | $0.13/s |
| "Ideal" cost (166.5 × 0.13) | ~$21.65 |
| **Actual model spend** | **$35–40** |
| **Cost per finished second** | **~$0.21–0.24** |

**The retry factor is the business model.** Pricing that assumes 1.0× loses money on every single job.

---

## 2. Cost breakdown per film — and why the shape matters

| Component | Estimated cost per 2:47 film | Share |
|---|---|---|
| **Video generation** | **$35–40** | **~95%** |
| LLM/VLM (≈150 photos analysed + story + prompt authoring + output safety checks) | $0.50–2.00 | ~3% |
| Object storage (~1 GB-month: originals, anchors, 35 clips, renders) | ~$0.02 | <0.1% |
| Compute (ffmpeg assembly + QC decode ≈ 15–20 vCPU-min; **no GPU**) | ~$0.02 | <0.1% |
| Egress (one ~130 MB download) | ~$0.01 | <0.1% |
| **Cloud infrastructure total** | **~$0.05–0.10** | **~0.2%** |

That shape is the single most important fact for the cloud decision.

---

## 3. The cloud-credits question, answered honestly

The question was: *which cloud is best for credits (e.g. the Microsoft startup $1K program)?*

**Verified current programs (August 2026):**

| Program | Self-funded / early tier | Higher tiers | Notes |
|---|---|---|---|
| **Microsoft for Startups Founders Hub** | **$1,000** (Ideate, idea-stage) → **$5,000** after business verification | up to $150K, but beyond $5K generally requires traction and Investor-Network affiliation | credits **expire 12 months** after issuance, no extensions. Open to bootstrapped/solo/pre-revenue — no VC or accelerator needed |
| **AWS Activate (Founders)** | **$1,000–$5,000**, self-serve with a company email + website | $25K–$100K via Portfolio tier (accelerator/VC/AWS-partner affiliation) | — |
| **Google for Startups Cloud** | **$2,000** MVP tier for earliest stage | **$200,000** for Seed–Series A; **up to $350,000** for AI-first startups | by far the largest ceiling, but the big tiers need qualifying stage/affiliation |

### The arithmetic that reframes the question

| Credit spent on… | What $1,000 buys |
|---|---|
| **Cloud infrastructure** | ~10,000 films' worth (at ~$0.10/film) |
| **Video generation** | **~25–28 films** |

**A $1,000 cloud credit is worth roughly 0.2% of what a $1,000 generation credit is worth to this
product.** Choosing a cloud provider to obtain infrastructure credits optimises the wrong 0.2%.

### What actually matters: is *generation* credit-eligible?

First-party models billed as cloud consumption can be paid for with cloud credits; a third-party API
billed directly cannot. So the real question is whether the video model you use is billed **through** the
cloud you hold credits on:

- **MiniMax H3** — billed **direct** to MiniMax. Cloud credits cannot pay for it. This is the model all
  the proven prompt knowledge is calibrated to.
- **Cloud-native video models** (e.g. Veo via Google Vertex AI, Nova Reel via AWS Bedrock, and whatever
  Azure AI Foundry currently offers) — billed as cloud consumption, therefore **credit-fundable**.

⚠️ **Do not treat that last bullet as verified.** Model availability, per-second pricing, keyframe/last-frame
support, and whether credits apply to generative-media SKUs all change frequently and vary by region.
**Pre-M1 task:** confirm, per provider, (a) which video models are available, (b) per-second price at
equivalent resolution, (c) whether `first_frame` **and** `last_frame` are supported — *without
`last_frame`, chaining is impossible and the entire quality thesis collapses* (`02 §1`) — and (d) whether
startup credits apply to those SKUs.

### Recommendation

1. **Build on MiniMax H3** (direct-billed). It's the proven quality path; every prompt pattern in the
   playbook is calibrated to it. Don't trade validated quality for credits before the product works.
2. **Take the Microsoft Founders Hub $1K** (or AWS/Google equivalent) for **infrastructure** — it will
   comfortably cover infra for the entire pre-revenue period, since infra is ~0.2% of unit cost. Note the
   **12-month expiry**: don't claim it before you're building.
3. **Choose the cloud on org fit and operational preference**, not credits. Azure if the surrounding
   organisation is Microsoft-centric; GCP if Drive ingest and a Veo-class second model matter most.
4. **Treat credit-funded generation as a routing option to validate, never a foundation.** The router
   (`02 §6`) exists precisely so a second model can be A/B-tested against H3 on measured QC pass rates.
   If a credit-funded model reaches parity on first-attempt pass rate, routing to it is nearly free
   margin — that's a real opportunity, but it must be *measured*, not assumed.
5. **Chase model-vendor credits/committed-use discounts directly.** A volume discount from the model
   vendor moves unit economics ~500× more than any cloud credit. That's the negotiation that matters.

---

## 4. Credit-aware routing

Because generation dominates cost, the router treats funding source as a first-class scoring input:

```python
def score(model, spec, ctx):
    price = model.estimate_cost(spec)
    if model.caps.billed_through in ctx.credit_funded_providers:
        price *= ctx.credit_discount_factor      # 0.0 while credits last
    quality = ctx.ledger.pass_rate(model.id, spec.device_family)   # learned, see 07 §5
    return price / max(quality, 0.05) + ctx.latency_weight * model.expected_latency(spec)
```

Dividing by measured pass rate is deliberate: a model that's 30% cheaper but fails QC twice as often is
**more** expensive. This is exactly the trap the retry factor exposes.

---

## 5. Pricing model

### 5.0 Nothing generates for free — this is a hard gate

**Generation is a paid action.** A user cannot produce video without (a) an **active subscription** and
(b) a **sufficient credit balance**. There is no free generation tier, no trial render, and no
"preview" that quietly costs us model spend.

Enforced in three places, because one check is not enough:

| Where | Check |
|---|---|
| **API — job submission / Gate B approval** | active subscription + `balance ≥ estimate` for the whole film, else `402 payment_required` with the shortfall |
| **Orchestrator — per segment** | hard **reservation** of the segment's estimated credits before its first clip is submitted; a job that can't reserve **pauses** instead of failing mid-chain |
| **Model adapter — per generation** | final balance assertion immediately before `submit()`; the last line of defence against a concurrency race overselling credits |

The per-segment reservation is not bureaucracy — with chaining, running out of credits mid-chain means
the *rest of the film cannot be generated at all* (the reference project hit HTTP 402 three times
mid-run). Reserve, then spend.

Free tier, if there is one at all, ends at Gate B: a user may upload, get curation, and see the
storyboard/beat table for free — a genuinely useful preview that costs us only VLM calls — but the
first video second requires payment. That is also the best possible conversion point, since they've
just seen exactly what they're buying.

### 5.1 DECIDED: the meter counts every attempt (Kling-style)

**A credit buys one second of *generated* video, not one second of delivered film.** Every generation
that produces a video consumes credits — including one the QC engine then rejects.

Credit unit, defined so multi-model routing stays invisible to the user:

```
1 credit = 1 second of 768P generation
2K generation = 1.6 credits/second        (derived: $0.13 ÷ $0.08)
```

Each model/resolution gets a **credit multiplier derived from its `price_per_second`** (`02 §1`). This
matters: it means routing a clip to a cheaper or credit-funded provider (`§4`) changes *our* cost without
changing the user's price. The margin from smart routing accrues to us.

| Parameter | Value | Basis |
|---|---|---|
| Raw cost per **generated** second (2K) | $0.13 | vendor list |
| Sell price per generated second (2K) | **$0.39–0.52** (3–4× raw) | covers storage, encode, LLM/VLM, support, margin |
| A 2:47 film at expected pass rate | ~270 generated seconds ≈ **$105–140** | measured: ~$35–40 COGS, retry factor 1.6 |
| Same film, worst case at a 3-attempt cap | ~500 generated seconds ≈ **$195–260** | must be disclosed as the ceiling |
| Draft pass (768P) | 1 credit/second | cheaper attempts — now the *user's* saving, not just ours |
| User-requested regeneration | charged | unchanged |
| Subscription tiers gate | monthly credit allowance, max runtime, resolution, concurrency, policy packs, editor export, watermark removal, BYO-model-key | — |

At the expected pass rate this retail band (~$105–140) is roughly what metering finished output would have
produced. The difference isn't average revenue — it's that **variance sits with the user and our margin per
generation is fixed**, whatever the pass rate turns out to be.

### 5.2 The billing rule and the two obligations that come with it

**THE RULE: if the vendor charged us, the user is charged. Full pass-through, no absorption.**

```
billable  ⟺  the provider billed us for this generation
credits   =  duration_s × credit_multiplier(model, resolution)
```

That single predicate replaces any notion of us eating attempts. Applied to every outcome seen in the
reference project, most "who pays?" arguments dissolve — because in the majority of failure modes **the
vendor doesn't bill us either**, so there is nothing to pass on:

| Outcome | Vendor billed us? | User charged | Note |
|---|---|---|---|
| Succeeded, QC accepted | yes | **yes** | — |
| Succeeded, QC rejected (dissolve / freeze / coverage) | yes | **yes** | a video was produced; this is the risk the user is buying |
| Succeeded, blocked by policy invariant or content ban | yes | **yes** | see support note below |
| Succeeded, user regenerates by choice | yes | **yes** | taste |
| Provider API error (4xx / 5xx) | **no** | no | nothing generated, nothing charged |
| `insufficient_balance_error (1008)` / 402 | **no** | no | verified in the reference project: nothing is charged on 402 |
| Invalid payload (our compiler bug) | **no** | no | the API rejects it before generating — cost is $0, so there's nothing to pass through |
| Download hung / re-fetched | yes, **once** | **once** | the video already exists server-side; re-fetching costs nothing extra |
| Provider stall → resubmitted | ⚠️ **unverified** | see below | — |

**Two implementation consequences:**

1. **Bill on confirmed vendor charge, not on our own status guesses.** Record cost per generation from the
   provider's own accounting where it's exposed, and reconcile against invoices. Otherwise a provider-side
   billing quirk silently becomes our loss or the user's overcharge.
2. **What MiniMax actually documents (checked 2026-08-17):**

   | Question | Answer | Source |
   |---|---|---|
   | Are failed generations charged? | **No** — *"Video generation failures or videos that trigger security review will not result in a deduction."* | [Video Packages](https://platform.minimax.io/docs/guides/pricing-video) |
   | Same rule for **pay-as-you-go**? | **Not documented.** The PAYG page states prices only ($0.13/s 2K, $0.08/s 768P) and is silent on failures | [Pay as You Go](https://platform.minimax.io/docs/guides/pricing-paygo) |
   | Is a 402 charged? | **No** — observed directly in the reference project (hit 3×, nothing charged) | our own run |
   | Can a task be cancelled? | **Only while `queued`.** *"Cancel a queued task or delete a succeeded or failed task record."* A **running** task cannot be cancelled | [API Overview](https://platform.minimax.io/docs/api-reference/api-overview) |
   | Are cancelled tasks charged? | **Not documented** | — |

   ⚠️ **Caveat on the first row:** that quote lives on the *Video Packages* (prepaid points) page, which
   enumerates Hailuo 2.3/02 and 1080p — **not H3**. It is the vendor's stated posture, not a guarantee for
   the PAYG balance path we actually use. Treat it as strong evidence, not as contract.

   **Consequence for the stall design.** Because cancellation only works while a task is `queued`:

   - Stalled **while queued** → cancel, then resubmit. No double exposure.
   - Stalled **while running** (the reference case — 47 minutes, no `updated_at` change) → **cannot be
     cancelled**. Racing a resubmission risks paying for two generations, and under pass-through the user
     pays for both.

   So the stall handler must: attempt cancel first; if the task is already `running`, either wait it out or
   resubmit **and absorb the duplicate ourselves** — charging the user here is indefensible, since they'd be
   paying twice for one clip through no fault or choice of their own. Cap the exposure by only racing after
   a long stall threshold.

   **There are TWO absorb cases, not one.** S6 identified the second while building the worker: a crash
   *inside the submit window*, after the intent is persisted but before the provider call returns. We hold
   no task reference and cannot know whether the provider accepted the request, so it is the same shape as
   the uncancellable stall race and takes the same answer — resubmit and absorb. The rule generalises: **we
   absorb whenever OUR failure, not the user's choice, may have caused a duplicate charge.** Both cases must
   write a ledger row with `credits_mc = 0` and `vendor_charged = true`, so absorbed cost stays visible as
   margin leakage rather than disappearing.

   **Remaining pre-launch task:** get written confirmation from MiniMax support that the no-deduction rule
   applies to PAYG, and what happens to a `running` task that is abandoned. Both are answerable by email
   and neither blocks M1.

**Support note (not a billing exception):** the policy-block row is the one case where a user pays for a
generation they can never receive. The billing engine has no exception for it — per the rule — but expect
chargeback pressure there, so give support the ability to issue goodwill credits as an `adjustment` ledger
row. That keeps the engine simple and the decision human.

**① Attempts must be pre-disclosed and capped, never silently spent.** Every auto-retry now spends the
user's money, and pre-disclosure is their only protection — so it's more important, not less:

- Gate B shows **expected credits** (clips × duration × credit multiplier × historical retry factor for
  those device families) **and the hard ceiling** at the attempt cap.
- The user sets a **retry budget per clip** (default 2, max 3) and approves it as part of Gate B.
- Live spend is visible during generation, per clip.
- Hitting the cap escalates to the user with the contact sheet and options (`04 §5`) — it never
  silently continues.

**② Spend the user's money on prevention, not repair.** With full pass-through our cost for a bad prompt
is zero and the user's is not, so prevention must be engineered deliberately rather than left to a margin
incentive that no longer exists:

- The pre-spend `TransitionSpec` validation (`02 §3`) becomes the highest-value code in the system. Every
  one of its nine rules now saves the *user's* credits instead of ours. It is free to run.
- **Draft-first at 768P** stops being a nicety and becomes the default flow — attempts cost the user 1
  credit/second instead of 1.6.
- **Fail fast:** QC should reject a doomed generation as early as it can be detected, and the router
  should prefer models with the best measured first-attempt pass rate for that device family
  (`§4`) — under B, a high pass rate is now a *user-facing feature* we can advertise, not just a margin
  lever.

### 5.3 Ledger consequences

Simpler than metering output: no absorbed-retry offsets anywhere.

- One `consume` row per **billable** generation, at that model/resolution's credit multiplier.
- Non-billable outcomes (the "no" rows in §5.2) write a **zero-credit** generation row — still recorded, so
  attempt counts, pass rates and COGS stay measurable in BI even though nothing was charged.
- Reservations (`03 §1`) now cover **attempts**, so the estimate basis must include the retry-factor
  assumption. Reserve to the **ceiling** (cap × clips), release the unused remainder on segment completion —
  otherwise a user with exactly the expected balance stalls mid-film on the first retry.
- **Margin per generation is now deterministic** (fixed multiple of vendor price), so gross margin no longer
  depends on QC pass rate.
- Keep tracking retry factor and first-attempt pass rate anyway (`07 §3.2`). They no longer protect margin —
  they now drive **quote accuracy, refund pressure and churn**, which are harder to see and slower to fix.

**Also meter** (they're small but they're real, and unmetered costs become surprises at scale): storage
GB-months, encode minutes, VLM calls, warehouse rows.

### Two hard requirements from the reference project

1. **Pre-flight balance check before every segment.** The reference run hit HTTP 402
   `insufficient_balance_error` **three times**, mid-chain. With chaining, a mid-chain stop means the rest
   of the film cannot proceed — so a job must reserve credits for the whole segment up front and pause
   cleanly rather than fail dirty.
2. **Per-project and per-clip hard ceilings** (default: 3× estimate per clip). A pathological clip in a
   repair loop must not be able to drain a project's credits.

### Record every attempt, billable or not

Attempts the vendor didn't charge for still get a **zero-credit** generation row (`03 §1`). If unbilled
attempts aren't recorded at all, attempt counts and first-attempt pass rate — which now drive **quote
accuracy** rather than margin — become invisible in BI, and a quote that's systematically low is how
pass-through pricing turns into churn.

---

## Sources

- [Microsoft for Startups 2026: Founders Hub Tiers, $150K Azure Credits, How to Apply](https://klymentiev.com/blog/microsoft-for-startups)
- [Microsoft for Startups in 2026: Azure Credits and How to Qualify](https://perkstack.co/blog/microsoft-for-startups-guide)
- [How to Get Microsoft Azure Startup Credits in 2026 (Up to $150,000)](https://creditforstartups.com/resources/microsoft-azure-startup-credits)
- [AWS Activate credits: tiers, eligibility, and alternatives](https://guptadeepak.com/startup-offers/guides/aws-activate)
- [AWS Activate Credits 2026: Founders vs Portfolio Tiers](https://klymentiev.com/blog/aws-activate-credits)
- [The 2026 Ultimate Guide to Google for Startups: Funding, Accelerators, and $350k in Credits](https://medium.com/google-cloud/the-2026-ultimate-guide-to-google-for-startups-4117c0c34416)
- [Google for Startups Cloud Program (2026)](https://grantedai.com/grants/google-for-startups-cloud-program-google-cloud-f0bb3c55)
- [Startups | Google Cloud](https://cloud.google.com/startup)
