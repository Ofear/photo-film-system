# CCR — AC-M1-03b measured: auto-repair halves the known-bad joins but does not reach 4.0

**Filed by:** S8 (Assembly & Delivery)
**Against:** `docs/01-ARCHITECTURE.md` §2 ("the hybrid this argument does justify") and
`docs/10-ACCEPTANCE-CRITERIA.md` AC-M1-03b
**Status:** **RESOLVED as a measurement. The criterion stands and is marked as failing.**
`docs/10` AC-M1-03b now records 1-of-5 under 4.0, the 55-62% reduction, and that widening the
search 375 -> 2500 moves results by < 0.15 so it is not a search-resolution limit. Chaining stays
the default, exactly as `docs/01 §2` already prescribed. The integrator verified the kdenlive
cross-validation independently: **7 `frei0r.scale0tilt` filters on exactly clips 05-09**, and
decoding frei0r's normalised form (0.5 = identity) gives 1.010 / 1.020 / 1.030 with Scale Y at
unity — S8's table digit for digit, ramps included. Two judgements worth keeping: filing this as a
validation result *requesting no contract change* was correct, and **not** asserting the failure in
the test — so it will not break when someone finally reaches 4.0 — is the right call.
**Kind:** validation result, no contract change requested

---

## What was asked

`docs/01 §2` proposes generating every clip in parallel and repairing each join in assembly instead
of paying for chained regenerations, and is explicit about its own standing:

> **Unvalidated — and it must be validated before it is relied on.** … The fixtures make it cheap to
> test: run the repair on the known-bad 06–09 joins and see whether they reach < 4.0.

That test has now been run.

## Result: the bar is not met

Estimated correction per join, then measured (mean absolute difference, greyscale 320×180 — QC
metric 1's basis, so these numbers sit alongside the corpus's recorded 12.02 / 12.94):

| Join | before | after repair | reduction | scale X | scale Y | brightness |
|---|---|---|---|---|---|---|
| clip_04 → clip_05 | 9.94 | 4.46 | 55% | 1.0125 | 1.0000 | −0.64 |
| clip_05 → clip_06 | 10.51 | **4.02** | 62% | 1.0125 | 1.0000 | −1.63 |
| clip_06 → clip_07 | 12.65 | 5.47 | 57% | 1.0125 | 1.0000 | −5.69 |
| clip_07 → clip_08 | 15.25 | 6.60 | 57% | 1.0125 | 1.0000 | −0.62 |
| clip_08 → clip_09 | 9.08 | **3.55** | 61% | 1.0125 | 1.0000 | −0.28 |

**One of five lands under 4.0.** Widening the search from 375 candidates per join to 2500 moves the
results by less than 0.15 (4.46→4.48, 4.02→3.95, 5.47→5.33), so this is not a search-resolution
limit. The residual is content that genuinely differs — which contradicts the premise the hybrid
rests on:

> the mismatch is **geometric and photometric, not semantic** — a small scale/offset plus a
> brightness step. That is a post-processing problem…

For these clips it is partly semantic. That is consistent with the other measured fact about
unchained generation: the model lands on `last_frame` only to ~12.3, and *landing on a different
composition* is not a framing error, so no warp removes it.

## What the same measurement establishes

The defect **model** is right, and this is the encouraging half. Given nothing but two frames, the
estimator independently recovers a **horizontal-only** widening of ~1.25% with vertical scale left
at unity. That is exactly what the editor did by hand: `Dairyco-2026.kdenlive` carries seven
`frei0r.scale0tilt` filters, on precisely these clips and no others, with `Scale X` 1.010–1.030 and
`Scale Y` 1.000 throughout — two of them already as the decaying ramp `docs/01 §2` describes.

| Clip | hand-applied Scale X | hand-applied Tilt X | ramp |
|---|---|---|---|
| clip_05 | 1.010 | −0.00625 | constant |
| clip_06 | 1.020 | −0.00781 | constant |
| clip_07 | 1.030 | −0.01406 | decays to identity by 5.58 s |
| clip_08 | 1.010 | −0.00781 | constant |
| clip_09 | 1.020 | −0.01406 | decays to identity by 3.75 s |

Every clip generated *chained* (clip_10 onward) carries no repair filter at all. So the hand-edit
record and the automatic estimate agree both on which clips are broken and on how.

It is also worth noting what the human's own repair achieved: he did not make these joins
invisible either. He shipped them.

## Recommendation

1. **Keep chaining as the default**, as `docs/01 §2` already says. Nothing changes today.
2. **Do not retire the hybrid.** A 57–65% reduction is real, and the criterion may be the wrong
   shape rather than the idea being wrong: a repaired 4.46 join in a film whose chained joins are
   2.2–4.2 is inside the band a viewer sees, even though it fails a threshold set at 4.0.
3. If the owner wants AC-M1-03b to stay as written, the next lever is not a better warp — it is
   `docs/01 §2` step 3: *chain-regenerate only the joins auto-repair can't fix*. On this corpus that
   is 4 of 5, so the saving the hybrid promises does not materialise on this material and would
   have to be demonstrated on a set with more compliant landings.

## What S8 shipped

- `pfs_assembly/repair.py`: `estimate_join_repair`, `apply_repair`, `repair_filter` (a `crop` with
  `eval=frame` plus `eq=brightness`, both decaying linearly to identity over 3 s — the shape of the
  two ramped hand repairs).
- **Off by default.** `plan_timeline` never sets it; `Item.repair` is `None` unless a caller asks.
- The measurement above is a test, not a claim in a document:
  `tests/assembly/test_corpus_repair.py`. It asserts the improvement and the horizontal-only shape,
  and deliberately does *not* assert the failure — a test that breaks when someone finally reaches
  4.0 would be the wrong test.
