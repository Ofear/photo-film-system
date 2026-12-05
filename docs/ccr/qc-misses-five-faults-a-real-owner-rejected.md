# CCR — the 11 metrics miss five faults that made a real owner reject half a delivered run

**Filed by:** the 2026-08-26 "last-call" production run — 8 new chained clips generated against the
live MiniMax H3 API to replace four transitions in `Dairyco-2026.mp4`
**Against:** `docs/04-QC-ENGINE.md` §2 (the 11 metrics), and `docs/10-ACCEPTANCE-CRITERIA.md`
**Status:** **OPEN**
**Kind:** missing capability, backed by a delivered run the owner rejected

---

## What happened

Eight clips were generated, measured against all 11 metrics, and **every one passed**. Joins came in
at 1.59–3.03 against metric 1's threshold of 4.0. Frozen tails were trimmed to zero. Dead holds were
under 0.25s. The dissolve metric was calibrated against five confirmed-good occluders before it was
trusted.

The owner then watched the run and rejected **four of the eight clips** in one message.

Every fault he named is real, was reproduced with a measurement afterwards, and **is invisible to all
11 metrics**. This is the failure mode `docs/04 §1` exists to prevent, arriving from a direction the
metric set does not look.

| # | What he saw | Measured afterwards | Which metric saw it |
|---|---|---|---|
| 1 | *"the image is zoomed-out in an instant"* | one frame differs from the next by **4.0×** the clip's own median | none |
| 2 | *"the camera zoom-in ... then stop and slow down in an un-natural way"* | a 0.38s run at **0.32×** median motion, mid-move | none |
| 3 | *"the start have a blur top and bottom lines"* | edge strip sharpness **0.05×** the middle of the same frame | none |
| 4 | *"the background is changing"* / *"it should show img125 as the background"* | the place behind the subject was replaced mid-shot | none |
| 5 | *"the truck drive backward and then continue forward"* | clip N travels **−291 px**, clip N+1 travels **+89 px** | none |

Fault 5 is the sharpest illustration. The seam between those two clips measured **2.68** — well
inside metric 1's pass band, and the second-best join in the whole run. Metric 1 compares two frames.
It cannot see that the object crossing them is moving in opposite directions.

---

## The five metrics that are missing

Numbering continues from `docs/04 §2`.

| # | Metric | Method | Proposed pass | Evidence from this run |
|---|---|---|---|---|
| 12 | **Re-frame** | frame-to-frame mean abs diff series; flag any *lone* spike ≥ 3× the clip's own median with no spike within 2 frames either side | no lone spike | 4.0× at 0.46s; **11.6×** and **14.5×** at 0.96s in two takes of one clip; 4.5× at 0.71s |
| 13 | **Edge band** | sharpness of the top and bottom 8% of the frame ÷ sharpness of the middle 20%, **only when the middle exceeds 1.0** | ≥ 0.35× | 0.09× top and 0.09× bottom on a clip's first frame |
| 14 | **Stall** | run of ≥ 5 frames below 0.35× median motion, **only while the frame still carries detail (> 3.0)** | no such run | 0.21s, 0.54s and 0.38s in one clip the owner called "un-natural" |
| 15 | **Travel direction** | best-fit horizontal shift per frame pair, summed over the moving span; compare the sign across a seam | signs must agree | −291 px then +89 px — a truck that reverses |
| 16 | **Background continuity** | VLM or feature match on the frame region outside the declared occluder, first vs last visible moment | same place | a hilltop became farm fields; a dairy yard arrived as bare trees and a wire fence |

Metrics 12, 13, 14 and 15 are cheap pixel measurements on frames the engine already decodes. Metric
16 needs the vision provider, so it belongs with metric 9.

### Two guards that must ship with them

Both were learned by watching the new detectors misfire on clips that were already accepted.

**Metric 13 and 14 must be conditional, not absolute.**

* A frame fully covered by an occluder is featureless. Its frame-to-frame difference is near zero
  *while the occluder is still moving*, because there is nothing left in the picture to count. An
  unconditional stall test fails every good occluder in the film. Measured: detail 1.0 and 0.4 at
  the two moments a correct balloon occluder was flagged.
* A plain sky or a plain ceiling has almost no detail. An unconditional edge-band test fails every
  outdoor shot and every shot with a painted ceiling. Measured: 0.02× on a clip whose top edge is
  simply blue sky.

**A new detector must be calibrated against known-good clips before it is believed.**

The first version of the dissolve check written for this run reported `DISSOLVE` on a clip that was
in fact correct. The threshold was wrong, not the clip. It was only settled by running the same test
across five occluders already confirmed by eye:

| Clip | Device | Scene detail | Lowest | Ratio |
|---|---|---|---|---|
| A | ceiling roll | 8.47 | 0.30 | 0.04 |
| B | whip pan | 9.32 | 0.47 | 0.05 |
| C | balloon | 12.39 | 0.72 | 0.06 |
| D | cup at the lens | 8.40 | 0.08 | 0.01 |
| E | ceiling → canopy | 10.45 | 0.40 | 0.04 |
| F | extinguisher powder | 11.88 | 0.51 | **0.04** |

F was the clip under suspicion. It sits exactly with the five. Detail collapse — not similarity to
the two anchors — is what separates a solid occluder from a blend, and the number that does it is
**≤ 0.20× the scene's own detail**. `docs/04 §2` metric 5 should carry this as its basis.

---

## Two prompt-side findings that belong with this

Neither is a QC metric, but both caused rejected clips and both are now proven.

**A timed beat boundary can become a cut.** One clip cut to a different camera position at 0.96s in
two separate takes. The prompt had a beat boundary at exactly `1.0s`. The model read it as a shot
change. Adding *"never cuts, never re-frames"* made it **worse** — 11.6× became 14.5×. Removing the
boundary and running the first 1.9s as one beat removed the cut entirely. **A prohibition does not
beat a structure that invites the thing being prohibited.**

**A direction stated in prose is not obeyed.** The prompt said *"enters frame from the left"* and the
model brought the truck in from the right in every take. Direction had to be lifted out of the prose
into a named top-level rule, stated in capitals, repeated for each part of the object, and paired
with metric 15 to verify it. Anything a later clip must agree with — direction, screen side, which
hand, which way a door opens — has to be treated as a contract between two clips, not as description
inside one.

---

## Who is affected

| Section | Effect |
|---|---|
| **S7 qc** | owns metrics 12–16 and the two conditional guards. The pixel four are cheap; metric 16 needs `BytesVisionProvider` |
| **S5 models** | the beat-boundary finding is prompt prose, so the fix lives in `pfs_models.prose`: a compiler should not emit a beat boundary inside a continuous action |
| **S4 planning** | metric 15 is a property of a *pair* of clips. `PlannedClip` has no field that says which way the occluder travels, so nothing today can even state the intent |
| **S8 assembly** | metric 15 fires at a seam, which is where assembly already measures. Same two frames |
| **S1 contracts** | new `MetricName` and `Reason` members. Additive |

Impact if left as it is: the engine reports a clean run and the owner rejects half of it. Every
number the engine printed was true. The set of numbers was incomplete, and an incomplete set that
prints "PASS" is worse than no engine, because it ends the conversation.

## What this run shipped meanwhile

The four pixel metrics exist as working code in the run's own tooling (`qc2.py` — re-frame, edge
band, stall) and as a one-off measurement for direction. They were each proved by running them
against the **rejected** takes and confirming they fire, before being used on a new take. That order
matters and should be the rule: a detector that has never caught the bug it was written for is a
guess.
