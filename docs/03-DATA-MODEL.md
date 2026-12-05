# PFS — Data Model, Storage & State

---

## 1. Entities

```
Tenant ──┬── User ──── Session
         ├── Subscription ──── CreditLedger (append-only)
         ├── PolicyPack
         └── Project
              ├── Asset ──── AssetAnalysis ──── PolicyFlag
              ├── ConsentRecord
              ├── Track ──── BeatGrid
              ├── Selection            (Gate A output)
              ├── Route ──── Segment ──── Clip
              │                            ├── TransitionSpec  (versioned)
              │                            ├── Generation ──── QCReport ──── QCMetric
              │                            └── ChainFrame
              └── Render ──── Rendition
```

### Key tables

```sql
-- Photos, immutable once ingested
asset(
  id, project_id, storage_key, sha256, phash,
  width, height, exif_orientation, captured_at,
  status,                       -- ingested | normalized | rejected
  created_at
)

-- VLM output; one row per (asset, analyzer_version) so re-analysis is comparable
asset_analysis(
  id, asset_id, analyzer_id, analyzer_version,
  people_count, faces_visible boolean, face_boxes jsonb,
  setting, activity, objects jsonb, on_image_text jsonb,
  tone,                         -- celebratory | neutral | somber | ceremonial | clinical
  quality_score, aesthetic_score,
  raw jsonb, created_at
)

policy_flag(
  id, asset_id, policy_pack_id, rule_id,
  severity,                     -- blocking | degrading | cosmetic
  reason, auto_excluded boolean, overridden_by, overridden_at
)

-- Ordered plan
route(id, project_id, version, target_runtime_s, connective_object, created_at, approved_at, approved_by)
segment(id, route_id, ordinal, boundary_kind)          -- HARD_CUT | CHAIN_START
clip(
  id, segment_id, ordinal,
  from_asset_id, to_asset_id,
  duration_s, resolution,
  spec_id,                      -- current TransitionSpec version
  chain_frame_key,              -- storage key of THIS clip's extracted last frame
  status                        -- planned | queued | generating | qc | accepted | rejected | escalated
)

transition_spec(
  id, clip_id, version, device_family, device_id,
  spec jsonb,                   -- the full TransitionSpec
  compiled_prompt text,         -- exactly what was sent
  compiler_id, compiler_version, model_id,
  created_at, created_by        -- 'planner' | 'repair:<rule>' | 'user'
)

generation(
  id, clip_id, spec_id, attempt,
  model_id, resolution, duration_s,
  external_task_id, status,
  submitted_at, first_seen_running_at, succeeded_at, updated_at_external,
  cost_usd, output_key,
  failure_kind,                 -- api_error | balance | stalled | download | policy | qc
  mutation_token                -- busts the idempotency cache on retry (see 01 §5)
)

qc_report(
  id, generation_id, verdict,   -- pass | repair | escalate
  severity_max, contact_sheet_key, created_at
)
qc_metric(id, qc_report_id, name, value, threshold, passed boolean)
```

### Append-only credit ledger

Never store a mutable balance. Balance is a fold over the ledger; this is the only way disputes and
double-spends stay debuggable.

```sql
credit_ledger(
  id, tenant_id, ts,
  delta_credits,                -- signed
  kind,                         -- grant | subscription_topup | reserve | release |
                                -- consume | refund | expiry | adjustment
  ref_type, ref_id,             -- e.g. ('generation', <uuid>) | ('segment', <uuid>)
  balance_after,                -- denormalized for audit, recomputable
  note
)
```

**Balances are a fold, and there are two of them:**

```
settled_balance  = Σ delta_credits WHERE kind IN (grant, topup, consume, refund, expiry, adjustment)
available_balance = settled_balance − Σ open reservations
```

Generation authorises against **available**, never settled. Otherwise two concurrent jobs both pass the
check and oversell.

```sql
credit_reservation(
  id, tenant_id, job_id, segment_id,
  credits_reserved, estimate_basis jsonb,   -- clips × duration × resolution × expected retry factor
  status,                                   -- open | consumed | released | expired
  expires_at,                               -- reservations must not leak on a crashed job
  created_at
)
```

**Rules:**

1. **No generation without an entitlement check** — active subscription *and*
   `available_balance ≥ segment estimate`. Enforced at API submission, at segment start, and immediately
   before each `submit()` (`06 §5.0`).
2. A segment's credits are **reserved** before its first clip is submitted, then `consume`d per
   generation and the remainder `release`d on segment completion. With chaining, running dry mid-chain
   strands the rest of the film — so reserve up front and **pause** rather than fail dirty.
3. Reservations **expire** (`expires_at`) so a crashed job can't permanently sequester a tenant's credits.
4. **Billing is full pass-through** (`06 §5.2`): every generation the vendor charged us for produces a
   `consume` row, QC-rejected attempts included. Outcomes the vendor did **not** charge for (API errors,
   402, invalid payloads) still write a **zero-credit** generation row, so attempt counts, pass rates and
   COGS stay measurable in BI. Goodwill refunds are `adjustment` rows issued by support, never a
   special case in the billing engine.
5. Ledger rows are **append-only**. Corrections are new `adjustment` rows, never updates.

---

## 2. Storage layout

```
{tenant}/{project}/
  originals/{asset_sha256}.{ext}          ← lifecycle: delete after N days
  normalized/{asset_id}.png
  anchors/{asset_id}_{ratio}.png
  chain/{clip_id}_last.png                ← the chaining artifact
  gen/{clip_id}/{attempt}.mp4
  qc/{clip_id}/{attempt}/contact.jpg
  qc/{clip_id}/{attempt}/metrics.json
  renders/{render_id}/{rendition}.mp4
  export/{render_id}/project.kdenlive
```

Content-addressed where possible (`originals` by hash) so duplicate uploads across projects dedupe.

**Retention (see `05`):**

| Class | Default | Rationale |
|---|---|---|
| originals | 30 days | processing only; nothing needs them after anchors exist |
| anchors, chain frames | project lifetime | needed to regenerate a clip |
| generations (rejected) | 14 days | needed for the Prompt Ledger's QC correlation, then prunable |
| generations (accepted) | project lifetime | reusable as style references (W2) |
| renders | project lifetime + tenant policy | the deliverable |
| prompts + metrics | **indefinite, de-identified** | this is the learning asset (`07 §5`) |

---

## 3. Job & step state machine

```
job:   created → planning → awaiting_gate_a → planning → awaiting_gate_b
                 → generating → assembling → delivering → complete
                 ↘ paused (balance | provider_outage)   ↘ failed   ↘ cancelled

step:  pending → ready → running → succeeded
                          ↘ retrying → running
                          ↘ awaiting_input → ready        (human gates)
                          ↘ failed → escalated
```

`job_step` is the unit of work, retry, and idempotency:

```sql
job_step(
  id, job_id, stage, item_key,        -- item_key = clip_id / asset_id / 'film'
  status, attempt, max_attempts,
  input_hash, output_ref,
  depends_on uuid[],
  not_before timestamptz,             -- delayed re-enqueue for polling
  updated_at, error jsonb
)
```

A scheduler tick promotes `pending → ready` where all `depends_on` are `succeeded` and
`not_before <= now()`. Polling an external task is just a step that sets `not_before = now() + 10s` and
returns to `ready`. Human gates sit in `awaiting_input` indefinitely — days is fine.

**Chain dependency is expressed in `depends_on`:** clip N+1's generation step depends on clip N's
*chain-frame extraction* step, which depends on clip N's *acceptance*. That single edge is what makes the
serial constraint explicit and resumable rather than implicit in a loop.

---

## 4. Multi-tenancy

Row-level security on `tenant_id`, storage prefix isolation per tenant, and per-tenant provider config
(so a tenant can bring their own model key — likely an enterprise ask). Policy packs are tenant-scoped;
**platform invariants are not** (`05 §1`).

---

## 5. Analytics separation

Operational Postgres is not the BI store. Change-data-capture (or a nightly ELT) into a warehouse, with
a star schema for the questions in `07 §6`. Rationale: BI queries over the prompt ledger — "which
occluder family has the best first-attempt pass rate?" — must never contend with the API's write path.
