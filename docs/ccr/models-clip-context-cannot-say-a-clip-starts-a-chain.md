# CCR — `ClipContext` cannot say "this clip starts a chain", so a segment start will not compile

- **Filed by:** S13 (integration), 2026-08-20
- **Affects:** `src/pfs_contracts/domain/spec.py::ClipContext`,
  `src/pfs_models/compilers/h3_keyframe.py::_require_resolved_opening`
- **Severity:** **blocks every multi-segment film.** The first clip of every segment after the
  first cannot be compiled at all.
- **Status:** **RESOLVED** by the owner's approval, 2026-08-20. `ClipContext.chains_from_previous`
  added (default `True`, so no existing construction changes meaning);
  `_require_resolved_opening` now tests the flag, with position answering only *is there a
  predecessor at all*; `pfs_pipeline._compile` carries `PlannedClip.chains_from_previous` through.
  `position_in_film` is now documented as 1-based on the field itself. The
  `xfail(strict=True)` XPASSed on the first run after the change and has been converted to a plain
  passing test — which is exactly why it was written asserting the correct behaviour.

## What's wrong

`H3KeyframeCompiler._require_resolved_opening` refuses any clip whose film position is > 1 when
`ctx.prev_clip_ending` is absent:

```python
index, _total = ctx.position_in_film
if index > 1 and not ctx.prev_clip_ending:
    raise prose.ProseViolation(...)
```

The rule is right and its evidence is real — 19b's opening was written from the source photo and H3
landed a man holding a wooden plaque that was never in it. But **film position is the wrong test.**
The planner already decides, per clip, whether it chains:

* `PlannedClip.chains_from_previous` — *"False for the first clip of every segment — that is what a
  boundary means, and it is what lets S6 fan the segments out in parallel."*
* `SegmentPlan.boundary_kind` — `CHAIN_START` or `HARD_CUT`.

A segment start is generated **from its source photo**, on purpose. There is no previous clip to
take an ending from, and waiting for one would destroy the concurrency the segment boundary exists
to create. `ClipContext` carries no field that can express this, so the compiler infers it from
position and gets it wrong.

## Evidence

Measured on the Wave 3 pipeline (`tests/pipeline/test_integration.py`, 12 synthetic photos → 5
representatives → 7 clips):

```
ord=0 seg=0 chains=False  whip_pan            camera_motion
ord=1 seg=0 chains=True   cloth_billow        object_occlusion
...
ord=5 seg=0 chains=True   cloth_billow        object_occlusion
ord=6 seg=1 chains=False  architectural_edge  architectural   <-- refuses to compile
segments: [('seg-1', 0, 'chain_start', 6), ('seg-2', 1, 'hard_cut', 1)]
```

Compiling each clip in turn, with `position_in_film` passed 1-based as S5's own suite fixes the
convention:

```
clip-01  ord=0  chains=False  -> OK        correct: the film's chain start
clip-02  ord=1  chains=True   -> refused   correct
...
clip-06  ord=5  chains=True   -> refused   correct
clip-07  ord=6  chains=False  -> refused   WRONG: a segment start, generated from its photo
```

`clip-07` is `seg-2`'s only clip, boundary `hard_cut`, and the compiler raises:

```
ProseViolation: clip 7 of the film has no ClipContext.prev_clip_ending; the opening must be
compiled from the resolved first frame, never from the source photo
```

### A second defect found on the way in, and it was mine

The first draft of `pfs_pipeline.stages._compile` passed `clip.ordinal` — which is **0-based** —
into `position_in_film`, which every construction in S5's suite treats as **1-based**
(`(1, 23)`, `(7, 23)`, `(1, 1)`). `_require_resolved_opening` tests `index > 1`, so the off-by-one
let **clip 2 compile with no `prev_clip_ending`** even though it chains: a false PASS on the one
rule that exists to stop 19b's fabricated plaque. Fixed in `stages.py`.

The base is undocumented on the field, which is what made the mistake available. Worth stating on
`ClipContext.position_in_film` in the same change as the field below.

## Minimal change

Additive and non-breaking — a new field with a default that preserves today's behaviour:

```python
class ClipContext(BaseModel):
    ...
    #: False only for a clip the planner marked as starting a chain (a segment start). Such a
    #: clip is generated FROM ITS SOURCE PHOTO by design, so it has no previous ending to
    #: describe, and requiring one would serialize the segments S6 fans out in parallel.
    chains_from_previous: bool = True
```

and the check becomes what it always meant:

```python
if ctx.chains_from_previous and not ctx.prev_clip_ending:
    raise prose.ProseViolation(...)
```

**As implemented**, position is still consulted for the one thing it can answer — whether the clip
has a predecessor at all — so the film's own first clip needs no flag and every existing
`ClipContext(position_in_film=(1, n))` keeps working:

```python
if index > 1 and ctx.chains_from_previous and not ctx.prev_clip_ending:
```

## Same family as two findings already on file

`docs/ccr/pipeline-integration-findings.md` finding 1 (`PhotoAnalysis.asset_id` parsed from a
filename) and the EXIF orientation bug before it. **A fact that one section decided was re-derived
by another from something that only correlates with it.** The decision exists — it is on
`PlannedClip` — and the shared type has no room to carry it.

## What pins it now

* `test_a_segment_start_compiles_without_a_previous_ending` — the former strict xfail.
* `test_a_chained_clip_refuses_to_compile_before_its_predecessor_exists` — keeps the off-by-one
  fixed.
* `test_every_compilable_clip_compiles_to_a_real_prompt` — compiles only what legitimately can be
  compiled pre-generation. **Never** "fix" a compile test by feeding a fabricated
  `prev_clip_ending`: a made-up previous ending is precisely the fabrication
  `_require_resolved_opening` exists to stop.
