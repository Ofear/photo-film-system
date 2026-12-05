# PFS — Architecture

---

## 1. Pipeline

Twelve stages. Each is a pure-ish function `(inputs, config) → artifact + metadata`, individually
retryable and individually cacheable.

```
 ①  INGEST       upload / Drive pull → normalize, EXIF-correct, dedupe (perceptual hash), thumbnail
 ②  UNDERSTAND   VLM per photo → people, faces-visible, setting, activity, on-image text, tone,
                 technical quality, objects, POLICY FLAGS
 ③  CURATE       cluster → select ~1 photo per 7s of runtime; apply policy exclusions  ──▶ GATE A
 ④  STORY        LLM → beats, ordered route, connective object, opening + end card
 ⑤  BEAT GRID    song → BPM, bars, drops; quantize clip durations to model's integer range
 ⑥  ANCHORS      face-aware crop/scale to a single ratio; verify faces + text survived
 ⑦  TRANSITIONS  per adjacent pair → choose occluder from what is IN those two photos;
                 enforce device-family variety                                          ──▶ GATE B
 ⑧  COMPILE      TransitionSpec → model-specific prompt
 ⑨  GENERATE     serial within a chain, parallel across chains; poll; stall-detect; chunked download
 ⑩  QC           join / motion / dissolve / coverage / lock / safety → pass · repair · escalate
 ⑪  ASSEMBLE     trim shared frame, concat, ambience normalization, music bed, residual colour match
 ⑫  DELIVER      encode ladder, thumbnail, share link, editor-project export
```

**Which stages need which models:** ② ③ ④ ⑦ are LLM/VLM work. ⑨ is the video model. **Everything else
is deterministic code.** That split is what makes the system model-agnostic — swapping a video vendor
touches ⑧/⑨ and nothing else.

### Human gates (deliberate, not a limitation)

- **GATE A — curated set.** User confirms which photos are in, sees policy flags. Cheap to change here,
  expensive later.
- **GATE B — beat table / storyboard.** Route, per-clip duration, transition device, and the actual
  prompt, before a single credit is spent.

Gate B is the reference user's own workflow, promoted to a product feature. His words: *"describe me the
camera transition that you want to do for clip 19 v2"* — and it caught design errors pre-spend every
time. Both gates support "approve all" for users who don't care.

---

## 2. The chain graph — the core data structure

Chaining (clip N+1's `first_frame` = clip N's *extracted real last frame*) is what removes per-join
repair work. It also imposes a hard serial dependency.

```
Film
├── Segment 1  [Clip 1 → Clip 2 → Clip 3]        serial within segment
├── Segment 2  [Clip 4 → Clip 5]                  ── segments run in PARALLEL ──
└── Segment 3  [Clip 6 → Clip 7 → Clip 8]
```

A **segment boundary** is a deliberate hard cut — a place where a visible discontinuity is *intended*,
so no chain frame is needed. The reference film had natural ones: the bumper→segment 2 cut, and the
cut-to-black at 0:36.

Consequences:
- Latency = **longest segment**, not the whole film. Splitting a 23-clip film into 4 segments cuts
  generation wall-clock ~4×.
- ④ STORY must therefore **emit segment boundaries as a first-class output**, not just an ordering.
- A failure inside a segment blocks only that segment's tail.

### Why not just generate every pair in parallel?

The obvious objection: both anchors are **uploaded images**, so every pair is known up front — clip A ends
on photo B, clip B starts on photo B, so A's ending *is* B's start and nothing needs to wait.

That is exactly right about the **inputs**, and exactly wrong about the **outputs**, because the model does
not honour the two anchors equally. Measured on the reference film's clips 05–09, which were generated in
precisely this parallel photo→photo way:

| | clip 05→06 | clip 06→07 |
|---|---|---|
| Shared uploaded anchor | `img54` | `img34` |
| How closely the clip **started** from it (`first_frame`) | **3.69** | **3.49** |
| How closely the previous clip **landed** on it (`last_frame`) | **12.37** | **12.20** |
| **The join the editor actually sees** | **12.02** | **12.94** |
| Brightness drift across the join | +1.8 | **−6.2** |

`first_frame` is honoured almost exactly; `last_frame` is treated as a *target it drifts around* by 12+.
So clip A does not end on photo B — it ends 12 away from photo B, while clip B starts 3.5 away from it. The
gap between those two numbers **is** the defect: *"each one was slightly missing a few pixels in the width
to be perfectly aligned to the end frame of the previous video."* Clips 06–09 are the ones that needed
manual repair, and they are exactly the clips generated this way.

Chaining (feeding A's *real* extracted last frame as B's `first_frame`) converts a 12-point join into a
2.6–3.7 one, because the only anchor the model respects is now doing the work.

### The hybrid this argument does justify

The parallel idea is still worth taking, because the mismatch is **geometric and photometric, not
semantic** — a small scale/offset plus a brightness step. That is a post-processing problem, and automating
it is precisely what was being done by hand in the editor:

1. **Generate all pairs in parallel** from uploaded anchors — full fan-out, wall-clock ≈ one clip.
2. **Auto-repair each join in assembly (⑪):** estimate the scale/translation and brightness/white-balance
   delta between A's real last frame and B's first frame, apply it as a short decaying ramp over B's opening
   frames, then re-measure.
3. **Chain-regenerate only the joins auto-repair can't fix** (content genuinely differs, not just framing).

Expected outcome: near-parallel wall-clock with chained-quality joins, and *no* extra model spend on the
joins that post-processing can absorb. Under attempt-based billing (`06 §5`) that saving goes to the user,
which makes it a competitive feature rather than an internal optimisation.

**Unvalidated — and it must be validated before it is relied on.** It is a strong hypothesis supported by
the fact that a human did it successfully by hand, not a measured result. The fixtures make it cheap to
test: run the repair on the known-bad 06–09 joins and see whether they reach < 4.0. Until that test passes,
**chaining remains the default** and this stays an optimisation behind a flag (`10 §4`, AC-M1-03b).

---

## 3. Deployment topology

```
                     ┌───────────────────┐
   Browser (TS/React)│  Web app (static) │
                     └─────────┬─────────┘
                               │ HTTPS
                     ┌─────────▼─────────┐
                     │  API (FastAPI)    │  auth, projects, gates, credits, signed URLs
                     └─────────┬─────────┘
                               │ enqueue / read state
              ┌────────────────▼────────────────┐
              │  Postgres  (job + step state)   │
              └────────────────┬────────────────┘
                               │
        ┌──────────────┬───────┴────────┬──────────────────┐
        │              │                │                  │
 ┌──────▼─────┐ ┌──────▼──────┐ ┌───────▼───────┐ ┌────────▼────────┐
 │ ingest/    │ │ analysis    │ │ generation    │ │ media worker    │
 │ anchors    │ │ (LLM/VLM)   │ │ (poll extern) │ │ (ffmpeg, QC,    │
 │ (ffmpeg,   │ │             │ │ long-lived    │ │  assemble)      │
 │  magick)   │ │             │ │ I/O-bound     │ │  CPU-bound      │
 └──────┬─────┘ └──────┬──────┘ └───────┬───────┘ └────────┬────────┘
        └──────────────┴────────┬───────┴──────────────────┘
                       ┌────────▼────────┐
                       │  Object storage │  originals · anchors · clips · renders
                       └─────────────────┘
```

Four worker classes because their resource profiles differ sharply:

| Worker | Profile | Scaling signal |
|---|---|---|
| ingest/anchors | CPU bursts, short | queue depth |
| analysis | network-bound, LLM/VLM latency | queue depth, provider rate limits |
| generation | **almost pure waiting** (3+ min per clip) | in-flight task count; high concurrency, low CPU |
| media | CPU-heavy, sustained (ffmpeg/encode) | queue depth; separate pool so encodes don't starve QC |

Generation workers must be cheap to keep alive while idle-waiting — an async poller handling many
in-flight tasks in one process, not one process per clip.

---

## 4. Orchestration

**Requirements, all learned from real failures:**

1. Steps last minutes to hours; the whole job can exceed an hour.
2. External tasks must be **polled**, and can **stall silently** — one reference task sat `running` for
   47 minutes with no progress while siblings finished in ~3.
3. Jobs must be **resumable** — a mid-run credit exhaustion (HTTP 402, hit 3×) or network drop must not
   discard completed work.
4. Human gates mean a job can **pause for days** awaiting a signal.
5. Retries must be **step-level**, not job-level.

**Recommendation for M1: Postgres-backed step state machine + Arq workers.**

- Each `job_step` row is `(job_id, stage, key, status, attempt, input_hash, output_ref, updated_at)`.
- A scheduler tick advances any step whose dependencies are satisfied.
- Human gates are just a step in `awaiting_input` — trivially supports days of pause.
- Polling external tasks is a step that re-enqueues itself with a delay.
- Low operational burden for a small team; everything is inspectable with SQL.

**Scale path: Temporal** (Python SDK) — durable timers and signals model this problem natively. Migrate
when concurrent-job count makes the hand-rolled scheduler the bottleneck, not before. Do **not** start
there; it's a lot of ops surface for an unvalidated product.

**Rejected:** cloud-native workflow engines (Durable Functions / Step Functions) — they'd bind the
orchestration layer to a provider before the provider decision is even made (see `06 §3`).

### Stall detection (mandatory, not optional)

Track each external task's `updated_at`. Unchanged for ~10 minutes ⇒ intervene; in the reference project
a fresh submission beat a task that had been stalled for 47 minutes. Never let a poll loop give up while a
task is still alive — query status directly before concluding failure.

**Escalation order matters, because cancellation is state-dependent** (MiniMax cancels `queued` tasks only —
a `running` task cannot be cancelled, per `06 §5.2`):

1. Task still `queued` → **cancel**, then resubmit. Clean, no duplicate cost.
2. Task `running` → cannot cancel. Wait to a longer threshold, then resubmit and **absorb the duplicate
   charge ourselves** rather than billing the user twice for one clip.
3. Record the duplicate as a zero-credit generation row so the true cost stays visible in BI.

Note that a provider without a cancel endpoint makes case 1 unavailable — another reason `Capabilities`
should carry the provider's task-control surface, not just its generation parameters.

---

## 5. Caching and idempotency — with one important subtlety

Every step is keyed by a hash of its inputs:

```
step_key = H(stage, config_version, input_artifact_hashes, params)
```

Re-running a job re-uses everything unchanged and only recomputes from the first changed step onward.
This makes iteration on a real project cheap, which matters enormously during development.

**The subtlety: video generation is non-deterministic**, so input-hash caching is only valid for
*accepted* outputs.

- Cache **hit** on an accepted generation ⇒ reuse. Correct and free.
- A **QC-driven retry with an identical prompt** must *not* hit the cache — it must include a
  `mutation_token` (attempt counter, plus whatever prompt edit the repair ladder applied) in the key.

Get this wrong and the repair loop returns the same rejected clip forever.

**Corollary worth designing for (from measurement W2):** because the same prompt yields wildly different
results, **an accepted take is an asset**. Store it and allow re-use as a style reference
(`reference_video`) — text alone cannot reproduce a take you liked.

---

## 6. Latency budget

Reference measurement: ~3 min per clip, 23 clips.

| Strategy | Wall clock |
|---|---|
| Naive serial chain | ~70 min + retries |
| 4 parallel segments | **~18–20 min** |
| 768P draft, 4 segments | ~12–15 min |

**Design consequence:** never present this as one opaque progress bar. Per-stage progress, per-clip
previews landing as they finish, and an interruptible job. The draft-first flow (768P for approval → 2K
final) means the user's *interactive* wait is minutes and the long render happens once.

**Draft-mode caveat that must surface in the UI:** 768P **garbles Hebrew** (and is unreliable for text
generally). Text-bearing shots can only be judged in the 2K pass.

---

## 7. Failure handling

| Failure | Response |
|---|---|
| Model returns 4xx/5xx | step retry with backoff; 3 attempts then escalate |
| Insufficient balance (402) | **pause the whole job**, notify; do not burn the remaining chain. Pre-flight a balance/credit check before each segment |
| Task stalls | resubmit after ~10 min of no `updated_at` change |
| Download hangs | chunked fetch, `timeout=120`, retries. A reference download hung forever at exactly 262144 bytes while the task had **already succeeded** — re-fetch, never regenerate |
| QC fail | repair ladder (`04`), max N attempts, then escalate to user with the measurement |
| Chain break | checkpoint every chain frame; resume from the last good one |
| Policy violation in output | regenerate with strengthened negative constraints; never auto-ship |

---

## 8. Assembly notes (⑪) that the design must account for

- **Measure the shared anchor frame before trimming it — do not trim unconditionally.**
  ~~Trim one frame off the start of every chained clip.~~ *(revised 2026-08-19; S8 measured it.)*
  The premise was that the anchor frame is duplicated across the join and reads as a 1-frame stall.
  **On this corpus it is never duplicated.** Measured on all 14 chained joins, the as-is difference
  is 2.15–4.16 at the analysis basis; a duplicated frame reads **0.000** through an H.264 re-encode.
  The reason is already in the chaining note: the model *honours* `first_frame` to ~3.5, it does not
  *reproduce* it — so there is no repeat to remove.

  Trimming anyway is usually harmless (±0.15) but sometimes actively wrong: at
  **`clip_15 → clip_16b` it costs 7.5 join points** (2.53 → 10.06, independently reproduced),
  landing that join inside the unchained known-bad band that chaining exists to escape, because
  clip_16b's second frame has already moved (0→1 differs by 9.77). Two other joins cross AC-M1-03's
  4.0 threshold the same way (13b→14, 17→18).

  The rule is not wrong, it was unconditional where the condition is cheaply measurable: a model
  that *does* reproduce its `first_frame` exactly — a different vendor, or our own repair path
  pasting an anchor in — produces a real duplicate, and then the trim is exactly right. So decide
  per join by measurement (`pfs_assembly.decide_shared_trim`), and keep `ClipCut.src_in` able to
  express it either way. Do **not** crossfade — that half was never in question, and a crossfade
  reintroduces the dissolve.
- **Ambience discontinuity is guaranteed.** Every generation invents its own room tone, so a hard splice
  has an audible tone jump. Plan for ducking under the music bed and/or normalizing/replacing ambience.
  The reference film hid this under the song; a product can't rely on the user always having one.
- **Keyframe-only encodes resist trimming.** `-c copy` will not trim these outputs (single keyframe).
  Assembly must re-encode, so the media worker needs a real H.264/H.265 encoder — trivially available in
  a container image, but it was the blocker on the reference machine.
- **End cards may legitimately be frozen.** Don't apply freeze rules to a logo card.
