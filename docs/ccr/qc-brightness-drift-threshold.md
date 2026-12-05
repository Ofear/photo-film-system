# CCR — the brightness-drift threshold is tighter than its own evidence range

**Filed by:** S7 (QC Engine)
**Against:** `docs/04-QC-ENGINE.md` §2, metric 2 (and `docs/10` AC-M1-03)
**Status:** **RESOLVED** — S1 ruled option 1, pass at `< 2.8`. `docs/04 §2` and AC-M1-03
updated by S1; `pfs_qc/thresholds.py` set to `2.8`; AC-M1-03 now scores 100% on the reference
film instead of 67%.
**Kind:** question, not a code change

---

## The inconsistency

`docs/04 §2` states metric 2 as:

| # | Metric | Pass | Evidence |
|---|---|---|---|
| 2 | **Brightness drift** | **< 2.5** | chained −1.4 to −2.7; unchained −6.2 |

The pass condition is `< 2.5`. The evidence range for *correctly chained* clips extends to
**−2.7**. So the documented threshold excludes part of the documented good range.

## What it measures on the corpus

Measured across the six chained pairs available in `fixtures/`, at the analysis basis
(`fps=6`, 320×180 greyscale), comparing each clip's extracted last frame to the next clip's
true first frame:

| Join | Drift |
|---|---|
| 09→10 | −1.55 |
| 10→11b | **−2.55** |
| 11b→12b | **−2.59** |
| 12b→13b | −2.04 |
| 13b→14 | −1.07 |
| 14→15 | −1.47 |

Two of six exceed `2.5`, both inside the documented `−1.4 to −2.7` range. All six are clips
the reference user **accepted and shipped**.

## Why this is not fixed locally

`CLAUDE.md` is explicit that these numbers are measurements, not opinions, and are not to be
re-derived. Widening the threshold to 2.75 would make the suite green and would be exactly the
move that empties an acceptance suite of meaning. So `thresholds.py` implements `< 2.5` as
written, and `test_chained_brightness_drift_stays_inside_the_documented_range` asserts the
measured outcome: two borderline pairs, all six inside the documented range, none blocking.

## Impact is bounded

Metric 2 is **degrading** (`docs/04 §3`), never blocking, so no accepted clip is rejected by
this — the two borderline pairs stay shippable and simply carry a warning. The visible effect
is on **AC-M1-03**, which asks for drift `< 2.5` on ≥90% of clips: the fixture corpus achieves
67% (4/6) on the chained run, so AC-M1-03 as written cannot pass on the reference film itself.

## Options for the owner

1. **Set the pass at `< 2.8`**, matching the evidence range's ceiling. AC-M1-03 then passes at
   100% on the corpus.
2. **Keep `< 2.5`** and relax AC-M1-03's 90% to a figure the reference film actually meets.
3. **Keep both** and accept that ~33% of correctly chained clips carry a cosmetic drift
   warning, which is a real cost in operator noise on the escalation screen.

S7 recommends option 1: the threshold looks like a rounded restatement of the evidence rather
than an independently measured bound, and it is the only option under which the reference
film — the thing the criteria were derived from — satisfies its own criterion.

---

## Resolution

S1 ruled **option 1**, and identified the `< 2.5` as a transcription error against the
evidence column rather than a measured bound. Unchained drift is −6.2, so 2.8 still separates
chained from unchained by a factor of 2.2 and the metric keeps its job.

Implemented:

- `pfs_qc/thresholds.py`: `BRIGHTNESS_DRIFT_MAX = 2.8`, with the ruling recorded at the
  constant.
- `test_chained_brightness_drift_stays_inside_the_documented_range` retained, now asserting
  that **all six** chained pairs pass while still bounding the measurements inside the
  documented −1.4 to −2.7 range.
- The two assertions that existed only to record the conflict (`over == 2`) are removed.
- `test_the_threshold_still_separates_chained_from_unchained` added, so widening the threshold
  cannot quietly continue past the point where the metric stops discriminating.
