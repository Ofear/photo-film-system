# CCR — AC-M1-08 has no measurable definition, and "no audible ambience jumps" has no criterion at all

**Filed by:** S8 (Assembly & Delivery)
**Against:** `docs/10-ACCEPTANCE-CRITERIA.md` §3
**Status:** **RESOLVED** — all three adopted by S1 in `docs/10` (commit 8349a6b). §1 is now the
measurable half of **AC-M1-08**: S8 was right that "the criterion that matters most" could not be
checked as written. §2 is **AC-M1-08b**, kept in full including the point that a scene detector
finds only 2 of 24 cuts *and that this is the system working* — recorded precisely because it will
otherwise be attempted again. §3 is **AC-M1-13**: `docs/01 §8` called ambience discontinuity
*guaranteed* and nothing graded it, which S8 was right to call a missing criterion rather than a
missing feature.
**Kind:** additive documentation change

---

`CLAUDE.md` requires acceptance criteria to be updated *in the same change as any design decision*,
and `docs/10` to be the single source. S8 owns neither, so the proposed rows are here.

## 1. AC-M1-08 needs a measurement, not a description

Current: *"output plays end-to-end: no 1-frame stalls, no per-clip crop/scale/brightness fixes."*
That is the right requirement and it cannot be checked as written — "no 1-frame stalls" needs a
number, and a stall is invisible in any still (`CLAUDE.md`: *measure, don't eyeball*).

Proposed pass condition:

> For every cut in the film, the mean absolute difference between the frame before the cut and the
> frame after it is **> 0.10** at the analysis basis (greyscale, 320×180). A duplicated frame
> measures 0.000 through an H.264 re-encode; the tightest genuine join in the reference film
> measures 0.129.

Measured on S8's assembly of the reference timeline: 24 joins, tightest 0.129, **zero stalls**.

## 2. Cut-point verification cannot use a scene-change detector

Worth recording in `docs/10` because it will be attempted again otherwise. A diff-peak detector run
over the reference film finds **2 of its 24 cuts**. That is the system working, not failing: a
chained join measures 2.1–4.2 against a median in-clip consecutive diff of 7.0, so the cut is
quieter than the motion inside the shots — which is the entire point of chaining from the previous
clip's real last frame.

Proposed pass condition:

> Cut points are verified by frame identity: at each item's start, the film's frame is compared with
> the planned source frame and its immediate neighbours, and the planned frame must be the closest
> match. Where consecutive source frames are indistinguishable at the measurement's noise floor
> (~1.5 for a re-encoded 2.5K frame), the cut is reported as *ambiguous* rather than as a pass or a
> failure.

Measured: **21 of 24 exact**, 3 ambiguous (`clip_04`, `clip_20`, `clip_21` — all near-static where
they are cut), 0 misplaced. Rendered frame count 4215, identical to the hand assembly's
`kdenlive:maxduration`.

## 3. A missing criterion: ambience continuity

`docs/01 §8` states the problem as a certainty — *"Ambience discontinuity is guaranteed"* — and
`docs/09` lists audio seams as a medium risk, but no AC grades it. It is measurable, so it should be.

Proposed, as **AC-M1-13**:

| ID | Criterion | Pass condition |
|---|---|---|
| AC-M1-13 | **Ambience continuity** | after normalization, the integrated-loudness step across every join is **< 3 LU**, and the count of audible steps (> 3 LU) is **zero**. Items with no audio contribute no step |

Measured on the 23 reference clips: max step **23.3 LU → 1.9 LU**, audible steps **18 → 0**, with one
clip (`segment_02`, −33.9 LUFS) hitting the +12 dB gain clamp and reported rather than lifted into
hiss.

3 LU is roughly the smallest level change a listener reliably notices on a cut. The criterion is on
the *maximum* step rather than the mean because one audible jump is one too many.

## Not proposed

**Cut-to-beat music sync.** `docs/10 §6` excludes it as unvalidated with no fixture, and that is
still true: the reference film's song was placed by hand at frame 730. S8 implemented the music bed
and ducking and deliberately did not implement beat sync — inventing a criterion for it would be
worse than the gap.
