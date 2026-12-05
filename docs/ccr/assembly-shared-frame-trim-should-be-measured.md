# CCR — the shared anchor frame is not actually duplicated, so the unconditional trim can make a join worse

**Filed by:** S8 (Assembly & Delivery)
**Against:** `docs/01-ARCHITECTURE.md` §8, first bullet
**Status:** **RESOLVED — the design instruction was changed, not the implementation.**
`docs/01 §8`'s first bullet no longer says "trim one frame off the start of every chained clip";
it says measure first, and carries S8's numbers. The integrator independently reproduced the
decisive case: `clip_15 -> clip_16b` is **2.533 as-is and 10.063 trimmed**, with clip_16b's frame
0->1 differing by 9.774, so the second frame really has already moved. S8's framing is what made
this easy to accept: the rule is not wrong, it was unconditional where the condition is cheaply
measurable. `ClipCut.src_in` can express the trim either way, and `decide_shared_trim` is how it
is chosen.
**Kind:** question about a design instruction, backed by a measurement

---

## What the design says

> **Trim one frame off the start of every chained clip.** The shared anchor frame is duplicated
> across the join and reads as a 1-frame stall. Do **not** crossfade — that reintroduces the
> dissolve.

The reasoning is sound and the *don't crossfade* half is not in question. The premise of the first
half is what the corpus contradicts.

## What the corpus measures

The anchor is **not** duplicated in any of the reference film's chained joins. Measured on all 14 of
them, comparing each clip's real last used frame with the next clip's first frame (mean absolute
difference, greyscale, 320×180 — QC metric 1's basis):

| Join | as-is | if the first frame were trimmed |
|---|---|---|
| clip_09 → clip_10 | 2.15 | 2.05 |
| clip_10 → clip_11b | 2.94 | 3.00 |
| clip_11b → clip_12b | 4.16 | 5.51 |
| clip_12b → clip_13b | 3.04 | 2.92 |
| clip_13b → clip_14 | 2.58 | 3.97 |
| clip_14 → clip_15 | 3.34 | 3.36 |
| clip_15 → clip_16b | **2.53** | **10.06** |
| clip_16b → clip_17 | 2.73 | 2.77 |
| clip_17 → clip_18 | 2.84 | 4.70 |
| clip_18 → clip_19b | 3.98 | 3.41 |
| clip_19b → clip_20 | 2.96 | 2.82 |
| clip_20 → clip_21 | 2.74 | 2.56 |
| clip_21 → clip_22c | 2.19 | 2.03 |
| clip_22c → clip_23b | 2.29 | 2.26 |

A duplicated frame measures **0.000** on this basis — verified, since an H.264 re-encode reproduces
an identical frame identically. Nothing here is close to zero. The reason is already in
`CLAUDE.md` rule 6: *"the model honours `first_frame` to ~3.5"* — it honours the anchor, it does not
reproduce it. 2.15-4.16 is that ~3.5, arriving exactly as documented.

So on this corpus the trim removes a frame that was never a repeat. Usually that is harmless
(±0.15). At **clip_15 → clip_16b it costs 7.5 join points**, because clip_16b's second frame has
already moved — and 10.06 is in the unchained known-bad band the whole chaining strategy exists to
escape. Two other joins cross AC-M1-03's 4.0 threshold in the same way (13b→14, 17→18).

## Why the rule is still right in general

A model that *does* reproduce its `first_frame` exactly — a future adapter, a different vendor, or
our own repair path pasting an anchor in — produces a real duplicate, and then the trim is exactly
right. The instruction is not wrong; it is unconditional where the condition is cheaply measurable.

## Proposed change

Make the trim **measured rather than assumed**: trim the first frame when it is a duplicate of the
predecessor's last frame, keep it when it is not. One frame difference either side, decided from two
frames that assembly has already decoded.

```
trim if mean_abs_diff(prev_last, first) < 0.10
```

0.10 comes from measurement, not taste: a duplicate returns 0.000, and the tightest genuine join
anywhere in the reference film is 0.129 (the hand assembly's own jump cut inside `clip_06`'s static
passage).

## What S8 shipped meanwhile

- **Default is the documented rule.** `plan_timeline(..., trim_shared_frame=True)` trims every
  clip the orchestrator marks `chained`, exactly as `docs/01 §8` says. A section does not silently
  overrule a design instruction.
- **The measured alternative is available and tested**: `measure.decide_shared_trim(prev_last,
  first, second) -> TrimDecision`, with `is_duplicate`, `should_trim` and `cost_of_trimming`.
- **The finding is pinned as a test** so it cannot quietly stop being true:
  `tests/assembly/test_corpus_film.py::test_the_shared_anchor_frame_is_not_actually_duplicated_in_this_corpus`.

## Who is affected

| Section | Effect |
|---|---|
| S6 orchestrator | none today: it passes `chained`, and what that triggers stays inside assembly |
| S7 qc | none, but the numbers agree with its metric 1 by construction, so a ruling here is visible in its join measurements |
| S4 planning | none |

Impact if left as it is: one join in a 23-clip film degrades from 2.53 to 10.06 — a visible hitch,
in a film whose *only* claim to smooth joins is that number.
