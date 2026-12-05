# PFS — Observability, Monitoring & BI

Requirement: monitor **everything** — usage, errors, users, servers, stability, credits, subscribers,
prompts, workflows, BI.

The unusual property of this system is that its most valuable telemetry is not infrastructure metrics but
**prompt outcomes**. Recording which phrasing produced which measured result is how the product gets
better than a competitor with the same model access. Design telemetry accordingly: infra observability is
table stakes, the Prompt Ledger is the asset.

---

## 1. Four planes, deliberately separated

| Plane | Question it answers | Store | Retention |
|---|---|---|---|
| **Telemetry** | is it up, fast, erroring? | metrics + traces + logs (OTel) | 15–30d raw, 13mo rolled up |
| **Workflow state** | where is job X, why is it stuck? | Postgres (`job_step`) — the source of truth, not a log | project lifetime |
| **Business** | credits, revenue, churn, unit cost | warehouse (star schema) | indefinite |
| **Prompt Ledger** | which prompt/device/model actually works? | warehouse, de-identified | **indefinite — this is the asset** |

Mixing these is the standard mistake. Workflow state must be *queryable transactional data* (a stuck job
is answered with SQL, not by grepping logs), while BI must never contend with the API write path.

**Standard:** OpenTelemetry for all three signals, so the backend (Application Insights / CloudWatch /
Cloud Monitoring / Grafana) stays a swappable choice — consistent with the provider-agnostic stance in
`06 §3`.

---

## 2. Instrumentation model

**One trace per job**, spanning hours, with a span per stage and per clip. Trace context propagates
through the queue (carry `traceparent` in the message envelope), so a clip's full history — analysis →
plan → compile → submit → poll → download → QC → repair → accept — is one navigable tree.

Universal span attributes:

```
tenant_id, project_id, job_id, clip_id, stage, attempt
model_id, compiler_version, resolution, duration_s
device_family, occluder_kind
cost_usd, credits_consumed
qc_verdict, qc_severity_max, failure_kind
```

Those last few are what make the traces *analysable* rather than merely browsable — you can ask "show me
p95 latency for MOTION_BLUR clips on model X that passed first try".

### Logging rules

- Structured JSON only; every line carries `tenant_id` + `job_id` + `trace_id`.
- **Never log prompts or photo content into the log plane.** Prompts live in `transition_spec`
  (transactional) and the ledger (analytical). Logs are the wrong retention class and the wrong access
  class for personal data.
- Log the **full external API error body** on failure — the reference project's real diagnoses came from
  exact strings like `insufficient_balance_error (1008)` and *"reference mode cannot be mixed with
  first_frame/middle_frame/last_frame; choose one"*. Truncating those wastes a debugging cycle.

---

## 3. Metrics — the dashboards

### 3.1 Service health (per service)

RED plus saturation: request rate, error rate by class (4xx/5xx/provider), p50/p95/p99 latency, queue
depth per stage, worker count, oldest-unacked-message age, DB pool saturation, CPU/mem.

**Alert on the ones that mean "the product is broken", not "a number moved":**

| Alert | Condition | Why |
|---|---|---|
| Queue starvation | oldest ready `job_step` age > 15 min | jobs silently not progressing |
| Generation stall rate | stalled/total > 10% over 1h | provider degradation (reference: one task stuck 47 min) |
| Provider error spike | 5xx or 402 rate > 5% over 15 min | outage or **balance exhausted** |
| **Balance floor** | platform provider balance < 3 days of forecast spend | 402 broke chains 3× in the reference project |
| QC first-pass collapse | first-attempt pass rate drops >15pp week-over-week | **model drift** — the highest-severity silent failure |
| Encode backlog | media queue depth > 2× worker capacity for 10 min | deliveries about to be late |
| Stuck gates | jobs in `awaiting_input` > 7 days | user abandonment signal, not an error |

### 3.2 Pipeline quality (the ones that matter most)

| Metric | Target | Note |
|---|---|---|
| **First-attempt QC pass rate** | > 65% | the master quality metric; drives retry factor and therefore margin |
| **Retry factor** (generations ÷ accepted clips) | < 1.5 | reference baseline **1.5–1.8** |
| Repair success rate by ladder rule | per-rule | tells you which repairs are worthless |
| Escalation rate (per film) | < 1 clip | how often a human is needed |
| Dissolve-detection rate by device family | — | catches a compiler regression instantly |
| Freeze rate by duration | — | validates the "5s, no slack" rule at scale |
| Cost per finished second | ~$0.21–0.24 | COGS truth |
| Cost per delivered film | ~$35–40 | — |
| Time to first draft / to final | 12–20 min | UX-critical |

### 3.3 Product & business

Funnel: project created → photos uploaded → **Gate A approved** → **Gate B approved** → generation started
→ film delivered → downloaded → shared. Per-stage drop-off is the roadmap input; my expectation is Gate B
is where users stall, since it's the most cognitively expensive screen.

Then: MAU/WAU, films per user per month, credits granted/consumed/expired, subscription MRR, ARPU, churn
and reactivation, plan-tier distribution, credit-pack attach rate, **gross margin per film** (retail −
COGS, computed from the ledger, not estimated), support-contact rate per film.

### 3.4 Safety & compliance

Policy flags raised per project by rule, **override rate per rule** (a rule overridden 90% of the time is
mis-tuned), output-safety catches (violations the model introduced that the prompt didn't request —
directly measures the value of `05 §3`), invariant blocks (fabricated-face/speech attempts), consent
attestations, deletion requests + fulfilment latency (a regulatory clock), and DSR volume.

---

## 4. Workflow observability (operator UI)

Because a job can run for an hour across dozens of steps, an internal operator view is not optional:

- Job list with state, tenant, age, stalled flag, spend so far.
- **Job detail = the step DAG**, rendered, with each step's status, attempt count, input hash, duration,
  and error. This is the single most useful debugging surface in the system.
- Per-clip drill-down: every `transition_spec` version (including `repair:<rule>` provenance), every
  generation attempt, its QC metrics, and its contact sheet.
- Actions: retry step, skip step, force-accept clip, pause job, refund credits, resubmit external task.
- **Replay:** re-run a job from stage N with a changed config, using the idempotency cache for everything
  earlier (`01 §5`). This is what makes tuning the QC engine or a compiler affordable.

---

## 5. The Prompt Ledger — the compounding asset

Every generation writes one immutable analytical row:

```
ledger_generation(
  generation_id uuid PRIMARY KEY,       -- AC-M1-09 is unenforceable without a key: a retried
                                        -- worker writes a second row and every rate computed
                                        -- from this table is quietly wrong. Dedupe by
                                        -- (prompt_hash, attempt, ts) does NOT substitute --
                                        -- ts differs between the two writes.
  ts, tenant_hash, project_hash, clip_role,
  model_id, compiler_id, compiler_version, resolution, duration_s,
  device_family, occluder_kind, occluder_entry, brightness_class,
  n_people, n_person_actions, prompt_token_count,
  prompt_hash, prompt_text,             -- de-identified: names/faces never enter here
  attempt, mutation_token, repair_rule_applied,
  qc_verdict, qc_severity_max,
  m_join, m_brightness, m_freeze_samples, m_mean_motion,
  m_dissolve_detected, m_coverage_peak, m_dead_hold_s, m_lock_variance,
  cost_usd, latency_s, accepted boolean, user_regenerated boolean,

  -- Added after S12's CCR. Without these the row cannot answer the question AC-M1-09 exists for.
  billable boolean,                     -- "the vendor did not charge us" vs "it cost zero".
                                        -- cost_usd = 0 alone conflates them, and the whole
                                        -- pass-through rule turns on which one it was.
  failure_kind text,                    -- FailureKind: why an attempt produced no video.
                                        -- Already an enum in domain/enums.py and a column on
                                        -- `generation` (03 §1), so this is a copy, not a concept.
  credits_consumed numeric,             -- NOT derivable from cost_usd: credits are a function of
                                        -- the multiplier per model and resolution (06 §5.1),
                                        -- which is exactly what routing changes WITHOUT changing
                                        -- the user's price. Recomputing it in the warehouse
                                        -- reconstructs a pricing decision from a COGS number and
                                        -- gets margin per tier wrong in both directions.
  payload_prompt_sha256 text,           -- join to the exact words (ModelPayload)
  payload_body_sha256 text              -- join to the exact request body sent
)
```

**Why the hashes are here rather than the prompt.** This table is de-identified and retained
indefinitely; the transactional `transition_spec.compiled_prompt` still has the names in it. Joining
"show me every outcome produced by these exact words" (§5.3, §5.4) by string-matching one against
the other does not work — and trying to make it work is how someone ends up copying
`compiled_prompt`, names and all, into the warehouse. The hashes make the join exact and keep the
identifiable text on the transactional side.

What this unlocks — each of these is a question that took a human five days to answer once:

1. **Pass rate per device family per model.** Feeds the router (`06 §4`) and the device library's risk
   columns. The reference scorecard was n=1 per device; this makes it statistical.
2. **Which repair-ladder rules actually work.** A rule with a low success rate is wasting credits and
   should be reordered or removed.
3. **Which prompt clauses correlate with which failures.** The reference project found
   *"settles exactly into the composition"* → freeze, and light-based occluders → dissolve, by hand across
   ~35 samples. At 10,000 samples this becomes measurable per-clause.
4. **Model drift detection.** Same prompt hash, same model, worse metrics over time. Providers change
   models under a stable name; without this you find out from user complaints.
5. **User taste vs QC.** Clips that pass QC but get regenerated by the user (`user_regenerated`) reveal
   where the metrics don't capture quality — the frontier for new metrics.

**De-identification is mandatory.** Prompts describe real people ("man in grey basketball t-shirt") and
are retained indefinitely; tenant/project identifiers are hashed and person descriptors generalised before
a row lands here. This is the one place where indefinite retention meets personal data, so it gets the
strictest treatment (`05 §4`).

---

## 6. BI questions the warehouse must answer on day one

Operational: what's our real cost per film, and per second? What's the retry factor this week vs last? Which
device family costs the most in retries? Which stage dominates wall-clock? What's our margin per plan tier?

Product: where do users abandon? Do users who see Gate B convert better or worse? How many films per
subscriber per month, by tier? Which policy rules get overridden most? What share of films need a human
escalation?

Strategic: is a credit-funded model at quality parity yet (pass rate by model, by device family)? Is our
first-attempt pass rate improving as the ledger grows — i.e. **is the learning loop real?**

That last question is the one that determines whether this is a product or a wrapper.

---

## 7. Implementation stance for M1

Don't build a data platform before there's a product. But **do** write the ledger row from day one — it's
one insert per generation, and it cannot be reconstructed retroactively.

| M1 | M2 | M3 |
|---|---|---|
| OTel traces/metrics/logs to one managed backend; Postgres step DAG; `ledger_generation` inserts; a handful of alerts (balance floor, queue starvation, provider errors) | Operator UI (job DAG + clip drill-down); ELT to warehouse; core dashboards (health, quality, funnel) | Full BI star schema; drift detection; router learning from ledger pass rates; anomaly alerts on quality |
