# PFS — QC Engine

The highest-value component. It's also the cheapest: pure arithmetic over decoded frames — no ML, no GPU,
deterministic, and fast. In the reference project a human ran these numbers by hand and caught **12
rejects out of ~35 generations**. That judgement is fully mechanizable.

---

## 1. Why measurement, not inspection

Three defects were **invisible** to visual inspection of a single frame, and all three shipped past a
first look:

| Defect | Length | Why the eye missed it |
|---|---|---|
| Headless people | 0.8s | 19 frames out of ~190 |
| Frozen tail | 1.9s | a frozen frame is a *well-composed* frame |
| 41%-frozen clip | 2.7s of 6.6s | contact sheet looked excellent — faces large, nicely framed |

> **A frozen tail looks GOOD in a contact sheet.** I praised a 41%-frozen clip on exactly that basis.
> Never judge motion visually.

Rule: **every generation gets measured; no generation is accepted on appearance.**

---

## 2. Metrics

All thresholds below are measured from the reference project, not invented.

| # | Metric | Method | Pass | Evidence |
|---|---|---|---|---|
| 1 | **Join** | mean abs diff, prev clip's last frame vs this clip's first frame | **< 4.0** | chained clips measured 2.6–3.7; unchained 12.5–17.7 |
| 2 | **Brightness drift** | mean-luma Δ across the join | **< 2.8** | chained −1.4 to −2.7; unchained −6.2. *Corrected from 2.5, which excluded part of its own evidence range: S7 measured 2.55 and 2.59 on two of the six chained pairs, all six being clips the user accepted and shipped. The metric's job is to separate chained from unchained, and 2.8 still does that by a factor of 2.2* |
| 3 | **Freeze** | frame diffs at `fps=6`; count samples < 2.0 | **≤ 4 samples** | clip 13 held 0.4–1.0 for 1.9s |
| 4 | **Mean motion** | mean of the same diff series | **> 15** | 13.20 (41% frozen) vs 34.61 (clean) |
| 5 | **Dissolve** | both scenes' features co-present in a mid window (histogram + edge correlation against both anchors) | **absent** | clips 12, 13, 16, 22/22b |
| 6 | **Coverage** (bright occluder) | count frames with mean luma > 200 | **> 0 and monotonic build** | cloth peaked 213; the milk that never happened never cleared 160 |
| 6b | **Coverage** (vapour/dark occluder) | monotonic build of occluder-region fraction; **no** brightness threshold | build present | cloud peaked 201 — *correct*; a naive threshold rejects a perfect clip |
| 7 | **Object lock** | centroid + area variance of a tracked colour region | ~0 for the locked span | emblem pixel-stationary at (450.0, 163.3) for 3.1s |
| 8 | **Landing** | final frame vs target anchor | informational only | 12–18 is normal *and irrelevant when chaining* |
| 9 | **Output safety** | VLM re-check of sampled frames against the policy pack | clean | the cheeseburger was never requested — the model added it |
| 10 | **Text integrity** | OCR sampled frames; compare to the spec's expected strings | exact match | Hebrew garbles at 768P; lowercase Latin scrambles |
| 11 | **Dead hold** | longest run of frames with mean luma < 16 or > 240 | **< 0.25s** | doorframe edge produced 0.67s of black |

**Metric 6/6b is the subtle one.** Judging a vapour pass by peak brightness would have thrown away the
clip the reference user called *"perfect"*. The occluder's `brightness_class` (from `TransitionSpec`)
selects which variant runs. Getting this wrong doesn't just cost money — it makes the engine reject
correct work, which is far worse than letting a flaw through.

### Always produce the contact sheet

An 8-frame `montage` across the full clip, stored with the QC report. Not for automation — for the human
in the escalation path, and for the user's regenerate dialog.

---

## 3. Severity model

From the reference project's judgement calls: two flawed clips were **deliberately kept** because every
alternative broke a harder rule. A QC engine that merely counts violations would have rejected both and
burned credits chasing a worse outcome.

| Severity | Meaning | Behaviour |
|---|---|---|
| **blocking** | unshippable | never accept; repair or escalate. Policy violations, fabricated speech, fabricated face, text corruption, headless/deformed people |
| **degrading** | visibly worse but shippable | repair up to N attempts, then **accept with a warning** and surface it |
| **cosmetic** | a purist would notice | record, never block |

Mapping: metrics 5, 9, 10 → **blocking**. 1, 2, 3, 6 → **degrading**. 4, 11 → **cosmetic** unless extreme.

**Context overrides are mandatory:**
- An **end card** is *expected* to freeze. Suppress metrics 3, 4 when `transition.role == END_CARD`
  (`ClipRole`, `02 §3`).
- A **deliberate hard cut** at a segment boundary has no join to measure. Suppress 1, 2.
- A **deliberate cut to black** (as used to hand the next clip an easy start) suppresses 11.

Blanket rule application is itself a defect. Encode the context.

---

## 4. Repair ladder

**A retry must mutate the prompt, not re-roll it.** Re-rolling a non-deterministic model sometimes
works, but every fix in the reference project was editorial. The ladder is the playbook's diff table
turned into code.

| Failed metric | Repair 1 | Repair 2 | Repair 3 | Then |
|---|---|---|---|---|
| Join / brightness (1,2) | re-extract chain frame, regenerate | rewrite the opening description from the *actual* chain frame, not the source photo | reduce duration | escalate |
| Freeze (3,4) | `duration_s -= 1` (floor 4) | add a `PersonAction` for every detected person + explicit no-hold clause | split into two shorter clips | accept if `degrading`, else escalate |
| Dissolve (5) | swap occluder to a `covers_fully` solid family | switch device family entirely (prefer MOTION_BLUR — structurally immune) | convert to walk-through | escalate |
| Coverage (6) | name a denser/larger occluder; add "no background visible at all" | change entry to `CAMERA_TRAVELS_INTO` | change device | escalate |
| Missing prop | force `entry = FROM_FRAME_EDGE` ("a hand reaches in from the left edge of frame holding…") | drop the prop from the spec | change device | escalate |
| Dead hold (11) | switch `brightness_class` dark → bright | change device family | — | accept (cosmetic) |
| Object lock (7) | add explicit lock language + four negations | reduce the move before the lock | — | escalate |
| Safety (9) | regenerate with targeted negative constraints; if food, forbid rendering contents ("the box stays shut throughout and its contents are never visible") | remove the offending object from the spec | drop the photo pair | **escalate, never auto-accept** |
| Text (10) | force max resolution; force CAPITALS for Latin | move text to an overlay in assembly instead of generating it | — | escalate |

**Caps:** max 3 repairs per clip, max spend per clip = 3× its base cost. Both configurable, both
enforced by the credit system so a pathological clip can't drain a project.

⚠️ **Every repair attempt is billed to the user** (`06 §5.2` — full pass-through). That changes this
engine's job in two ways:

1. **Prevention beats repair.** The pre-spend `TransitionSpec` validation (`02 §3`) is free; a repair is
   not. Any failure pattern that can be caught at validation time must be caught there instead of here.
2. **The retry budget is the user's, and they set it.** The ladder must respect a per-clip cap the user
   approved at Gate B, report spend as it goes, and stop at the cap rather than continuing — an
   auto-retry loop spending someone else's credits without disclosure is the single worst behaviour this
   component could have.

Consequence for metric design: prefer cheap early rejection. If a defect is detectable from the first
second of output, don't wait for a full decode — the sooner a doomed attempt is abandoned, the less of
the user's money the next attempt starts from.

**Every repair is recorded** as a new `transition_spec` version with `created_by = 'repair:<rule>'`. That
is what makes the ladder measurable — and eventually learnable (`07 §5`).

---

## 5. Escalation

After the cap, don't silently ship and don't silently retry. Escalate to the user with:

1. the contact sheet,
2. the failed metric in plain language ("the last 2.7 seconds are frozen"),
3. **two alternative device suggestions** with different families,
4. the credit cost of each option.

This is precisely what the human loop did — *"the transistion is bad, describe me the camera transition
that you want to do for clip 19 v2"* — and it converged in one iteration every time.

---

## 6. Implementation notes

- Pure functions over `numpy` arrays of decoded frames. No model calls except metrics 9 and 10.
- Decode **once** per generation at `fps=6` for motion work, plus first/last frames at full res, plus
  8 stills for the sheet. Cache the decode.
- Metric 5 (dissolve) is the only non-trivial one: correlate a mid-transition window against both
  anchors; simultaneous high correlation with both = a blend. Needs tuning against the reference
  project's known-bad clips (12, 13, 16, 22, 22b) and known-good ones (07, 15, 17, 20, 22c).
- **The reference clips are the test fixtures.** 23 accepted + ~12 rejected clips with known verdicts is
  a labelled regression suite. Keep them; a QC change that flips any known verdict is a bug. This is the
  single most valuable test asset available and it already exists.
