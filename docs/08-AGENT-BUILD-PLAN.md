# PFS — Parallel Agent Build Plan

Requirement: build the system with **multiple agents, each owning a section like a team**.

This is achievable, but it inverts the usual priority. With one developer, interfaces can stay fluid and
get discovered. With N agents working simultaneously, **the interfaces are the product for the first
phase** — they're the only thing preventing twelve confident implementations that don't fit together.

---

## 1. The three rules that make parallelism work

**Rule 1 — Contracts are frozen before any section starts.**
Two artifacts, both authored *once*, by *one* owner, before Wave 1 opens:
- **Domain contracts** (Python): the protocols, dataclasses and enums in `02-INTERFACES.md`.
- **HTTP contract**: an OpenAPI document for every endpoint the web app needs.

Nothing else blocks. Everything else can be built against these two.

**Rule 2 — One section, one directory, no cross-writes.**
A section may only create/edit files inside its own package. It reads shared contracts; it never edits
them. Violation of this rule is what produces merge chaos in multi-agent builds — not disagreement about
logic.

**Rule 3 — Every section ships a fake and contract tests.**
A section's dependencies are consumed as **fakes** (deterministic, offline, instant), never as another
team's in-progress code. This is what lets QC be built with no model access, the web app with no backend,
and assembly with no generated clips. The fakes are deliverables, not scaffolding.

### Contract-change protocol (the part that usually gets skipped)

Frozen ≠ perfect. Sections *will* discover that a contract is wrong. So:

1. The section files a **Contract Change Request**: what's wrong, the minimal change, who's affected.
2. Only the **contracts owner** edits shared types — never the requesting section.
3. Changes are **additive by default** (new optional field, new protocol method with a default).
4. A breaking change bumps `CONTRACT_VERSION` and is broadcast; affected sections update deliberately.
5. Meanwhile the requester proceeds using a local adapter, so nobody blocks on a negotiation.

Without this protocol, agents quietly patch shared types to unblock themselves and you get twelve
divergent definitions of `ClipSpec`.

---

## 2. Repository layout = the ownership map

Directory boundaries *are* team boundaries. One glance tells any agent what it may touch.

```
pfs/
├── contracts/              ← S1 ONLY. Everyone else reads.
│   ├── domain/             types, enums, dataclasses (TransitionSpec, ClipSpec, Capabilities…)
│   ├── protocols/          VideoModel, LLMProvider, VisionProvider, Storage, Queue, Encoder…
│   ├── fakes/              reference fakes for every protocol
│   ├── conformance/        contract test suites every implementation must pass
│   └── openapi.yaml        the HTTP contract
├── ingest/                 ← S2
├── analysis/               ← S3
├── planning/               ← S4   (route, segments, beat grid, device library, variety)
├── models/                 ← S5   (compilers + provider adapters + router)
├── orchestrator/           ← S6   (step state machine, scheduler, workers, idempotency)
├── qc/                     ← S7
├── assembly/               ← S8
├── api/                    ← S9   (FastAPI, auth, tenants, credits, gates)
├── web/                    ← S10  (TypeScript/React)
├── policy/                 ← S11  (policy packs, invariants, consent, output verification)
├── telemetry/              ← S12  (OTel, ledger writer, operator UI, dashboards-as-code)
├── migrations/             ← additive only; each section owns its own tables
├── fixtures/               ← the reference corpus (see §5). Read-only for everyone.
└── docs/                   ← these documents
```

**Database rule:** each section owns its tables (per `03`). Migrations are additive and forward-only, one
file per change, named with the owning section. No section alters another's table; cross-section reads go
through the owning section's module, not raw SQL.

---

## 3. Sections

Each entry is a team brief. "Must not touch" is as important as "delivers".

### Wave 0 — blocking, one agent, nothing else runs

**S1 · Contracts & Core Domain**
- Delivers: everything in `contracts/` — domain types, protocols, `Capabilities`, `TransitionSpec` with its
  validation rules, fakes for every protocol, conformance suites, `openapi.yaml`, `CONTRACT_VERSION`.
- Source of truth: `02-INTERFACES.md` (domain), `03-DATA-MODEL.md` (entities).
- Definition of done: every protocol has a fake that passes its own conformance suite; `TransitionSpec`
  validation rejects all of **V1–V9** and defers **V10–V11** correctly (`02 §3` — the two-phase split is the
  easiest thing here to get wrong, and it shapes both the Gate B contract and the generation worker); every
  leaf type in the `02 §7` inventory is defined; OpenAPI validates and generates a TS client.
- Must not touch: any implementation package.
- **This is the highest-leverage work in the project.** Every other section inherits its quality.

### Wave 1 — all parallel, all depend only on S1

**S2 · Ingest & Anchors**
- Upload + Drive OAuth pull; normalization; **EXIF orientation correction** (a real reference bug —
  `Orientation=6` produced a sideways clip); perceptual-hash dedupe; face-aware crop to a single ratio;
  anchor verification (faces and text survived the crop).
- Watch: writing an intermediate PNG mid-pipeline handles the orientation flag differently than reading the
  JPEG directly — always verify the **final** anchor.
- Done when: 148 mixed-orientation reference photos produce correct 16:9 2560×1440 anchors, verified
  against the recorded crop offsets.
- Must not touch: analysis, planning.

**S3 · Analysis & Curation**
- VLM adapters behind `VisionProvider`; per-photo analysis schema (people, faces-visible, setting,
  activity, objects, on-image text, **tone**, quality); clustering; selection to ~1 photo per 7s.
- Consumes `policy/` via protocol (fake in Wave 1).
- Done when: on the reference corpus it excludes every photo on the known exclusion list (memorial,
  military, safety drills, sensitive-cause, somber) with zero false negatives, and selects ≥80% of the
  photos a human actually chose.
- Must not touch: prompt text, model adapters.

**S4 · Story & Planning**
- Route + **segment boundaries** (parallelism depends on these), connective-object selection, beat grid
  from the track, duration quantization to model capability, transition device selection from the device
  library, **variety enforcement on device family**.
- Owns the device library as data (`02 §5`).
- Done when: given the reference selection it produces a route with segment boundaries at the natural hard
  cuts, and never selects the same device family twice consecutively.
- Must not touch: prompt compilation (emit `TransitionSpec`, not prose).

**S5 · Model Adapters, Compilers & Router**
- `H3KeyframeCompiler`, `H3ReferenceCompiler`, the MiniMax adapter (submit/poll/fetch with **stall
  detection** and **chunked resumable download**), the capability-aware router.
- Owns all prompt prose. Every template in `02 §4` and the playbook's Part II lives here.
- Done when: compiling the reference project's 23 accepted `TransitionSpec`s reproduces the actual sent
  prompts semantically; the adapter passes conformance against a recorded-HTTP fake; router degrades
  correctly for a model lacking `last_frame`.
- Must not touch: planning logic, QC.
- **Note:** needs a real API key for live tests. Everyone else must be able to work without one.

**S6 · Orchestration**
- `job_step` state machine, scheduler tick, dependency resolution, queue abstraction, idempotency and the
  `mutation_token` cache-busting rule, delayed re-enqueue for polling, resumability, pause-on-402,
  per-segment credit reservation.
- Done when: a simulated 23-clip 4-segment film runs against fakes; killing the worker mid-run resumes
  with zero duplicated work; a simulated 402 pauses cleanly; chain dependencies serialize within a segment
  and parallelize across segments.
- Must not touch: any stage's business logic — it only sequences.

**S7 · QC Engine**
- All 11 metrics, severity model with context overrides, repair ladder, contact sheets.
- Done when: it reproduces the **known verdicts on the reference corpus** — every rejected clip rejected
  for the documented reason, every accepted clip accepted, including the two deliberately-kept flawed ones
  and the vapour-pass exception (peak 201 must pass).
- Must not touch: prompt text (it *requests* a repair by rule; S5 renders the words).
- **Second-highest-leverage section.** Ships with the labelled fixture suite as its test.

**S11 · Policy & Safety**
- Policy pack schema + engine, platform invariants (fabricated face/speech) as hard gates, banned-verb
  validation, output-frame safety verification, consent records.
- Done when: the reference policy pack expressed in YAML reproduces every documented exclusion and
  content ban; invariants cannot be disabled by any config path; a cheeseburger frame is caught by output
  verification.
- Must not touch: curation ranking logic (it supplies verdicts; S3 applies them).

**S9 · API, Auth, Entitlements & Credits**
- FastAPI implementing `openapi.yaml`; tenants/users/RLS; append-only credit ledger with
  reserve/release/consume/refund semantics and the two balance folds; subscriptions; **the entitlement
  gate** (no generation without an active subscription + sufficient available balance); gate
  approve/reject endpoints; signed URLs.
- Done when: both balances are always correct folds; **concurrent jobs cannot oversell** (proven under a
  parallel-request test); a job without an active subscription is refused at submission with the
  shortfall; reservations expire and release on a simulated crash; free access ends exactly at Gate B.
- Must not touch: pipeline internals.

**S12 · Telemetry & BI**
- OTel setup with queue-propagated trace context, span attribute conventions, `ledger_generation` writer,
  alert definitions, operator job-DAG UI, dashboards-as-code.
- Done when: one job produces one coherent trace across all stages; every generation writes exactly one
  de-identified ledger row; the balance-floor and queue-starvation alerts fire in a simulation.
- Must not touch: business logic; instrument via decorators/middleware, never by editing other sections'
  logic inline.

### Wave 2 — needs Wave 1 fakes to be real enough

**S8 · Assembly & Delivery**
- Shared-frame trim, concat, ambience normalization, music bed + ducking, encode ladder, thumbnails,
  editor-project export (kdenlive XML first).
- Done when: given the 23 reference clips it produces a film matching the hand-assembled
  `Dairyco-2026.mp4`'s cut points, with no 1-frame stalls at joins and no audible ambience jumps.
- Watch: `-c copy` will not trim these files (single keyframe) — re-encoding is required, so the container
  image needs a real H.264 encoder.

**S10 · Web App**
- Upload, **Gate A** (curation review with explained flags), **Gate B** (storyboard/beat table — the
  highest-value screen; the reference user asked for it by name), job progress with per-clip previews,
  regenerate dialog with cost, delivery, billing screens.
- Builds against the **mock server generated from `openapi.yaml`** from day one — it never waits for S9.
- Done when: the full happy path is exercisable against the mock, plus the escalation and gate-rejection
  paths.

### Wave 3 — integration

Swap fakes for real implementations one section at a time, in dependency order, running the acceptance
suite (§5) after each swap. Single integrator agent; section agents remain available for fixes.

---

## 4. Dependency graph

```
                        ┌──────────────┐
                        │  S1 CONTRACTS│  (blocking)
                        └───┬──────────┘
   ┌────────┬────────┬─────┴──┬────────┬────────┬────────┬────────┐
   ▼        ▼        ▼        ▼        ▼        ▼        ▼        ▼
  S2       S3       S4       S5       S6       S7      S11      S9      S12
ingest  analysis  planning  models  orchestr   qc     policy   api   telemetry
   │        │        │        │        │        │        │        │
   └────────┴────────┴────┬───┴────────┴────────┴────────┘        │
                          ▼                                       │
                    S8 assembly                    S10 web ◀──────┘
                          │                            │  (via openapi mock)
                          └──────────┬─────────────────┘
                                     ▼
                              Wave 3 integration
```

Nine sections run truly concurrently in Wave 1. The only hard serialization is S1 first and integration
last.

---

## 5. Acceptance — the reference corpus is the test suite

This is the project's luckiest asset: **a complete worked example with known verdicts already exists.**

`fixtures/` contains:
- the 148 source photos with the human exclusion list,
- the recorded crop offsets for every anchor,
- 23 accepted clips + ~12 rejected ones, each with its documented defect,
- the 23 `TransitionSpec`-equivalent prompts as actually sent (preserved in
  `final videos/prompt-scripts/`),
- the measured QC numbers (joins 2.6–3.7, brightness < 2.7, the freeze table, coverage peaks 213/201/160),
- the finished film.

Three acceptance tiers:

| Tier | Test | Gate |
|---|---|---|
| **Unit/contract** | every implementation passes its conformance suite | per section |
| **Golden verdicts** | QC reproduces every known accept/reject **for the documented reason** | S7 done |
| **End-to-end replay** | the pipeline, given the same 148 photos and the same track, produces a route and specs a human would recognise as equivalent — then generates and passes QC | Wave 3 done |

The golden-verdict tier is what protects against the subtlest regression class: a QC change that starts
rejecting *correct* work. The vapour-pass case (peak 201 must **pass**) is the canary.

---

## 6. Running the agents in practice

- **One worktree per agent** (`isolation: "worktree"`), so parallel edits can't collide on disk.
- **Each agent gets: its section brief (§3), `docs/`, `contracts/`, `fixtures/` — and no other section's
  source.** Withholding sibling source is deliberate: it forces contract use instead of reaching into
  internals.
- **No agent gets the API key** except S5. Every other section works against fakes.
- **A standing review agent** per wave: checks ownership violations (files touched outside the section),
  contract drift, missing fakes, and untested public functions. Cheap, and it catches the failure mode
  that actually kills parallel builds.
- **Integration is one agent, not a committee.**
- Cadence: S1 must be *reviewed by a human* before Wave 1 opens. It's the one artifact where a mistake
  multiplies across twelve teams.

## 7. What I'd expect to go wrong

Stated in advance so it's recognisable when it happens:

1. **Contract churn in week 1.** Expect 5–15 change requests. That's healthy — provided they flow through
   the protocol in §1 and not through direct edits.
2. **S4 and S5 arguing over who owns wording.** The line: S4 emits *structure* (`occluder.kind = CLOTH`),
   S5 emits *prose*. If S4 ever contains a sentence that reaches the model, the boundary has leaked.
3. **S7 tuning to the fixtures instead of to the phenomena** — an overfit dissolve detector that only
   catches the five known-bad clips. Mitigation: hold out two rejected clips from S7's development set.
4. **S10 designing screens the pipeline can't feed.** Mitigation: Gate B's schema comes from
   `TransitionSpec`, not from a mockup.
5. **Everyone under-instrumenting**, because S12 "owns" telemetry. Span attributes are a shared
   convention; each section must emit its own.
