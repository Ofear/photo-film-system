# CCR — a prop can arrive from the frame edge without a hand to carry it

**Filed by:** the 2026-08-27 ClientCo keyframe round, compiling clip 1 of a six-clip teaser
before any spend
**Against:** `src/pfs_contracts/domain/values.py` (`Prop`), `src/pfs_models/prose.py`
(`prop_sentence`)
**Status:** **APPLIED** — additive, no `CONTRACT_VERSION` bump
**Kind:** two ideas conflated in one enum member

---

## What happened

Clip 1 of the teaser opens on a coordinator reading one Protocol and lands on the same
coordinator with seven named study documents in the air around her. The documents are absent
from the resolved first frame, so V10 requires `EntryMode.FROM_FRAME_EDGE` — correctly, and the
spec says so.

`prose.prop_sentence` then compiled this:

> A hand reaches in from the left edge of frame holding loose printed pages and thick
> spiral-bound study manuals titled Protocol, eCRF Completion Guidelines, Laboratory Manual,
> Imaging Manual, Pharmacy Manual, Safety Reporting Guidelines and GCP, at clearly different
> sizes and different distances from the lens, tilted at different angles and overlapping each
> other, filling the air around her and still moving.

One hand, holding seven manuals, at seven different distances from the lens. The sentence is
not merely awkward — it is unbuildable, and a model handed an unbuildable instruction resolves
it by dropping most of it. Which half it drops is not predictable.

## Why the gap existed and was invisible

`FROM_FRAME_EDGE` earned its place fixing a real failure: clip 19 described a milk carton as
already present, the carton was not in the resolved frame, and H3 substituted what really was
there — twice. Clip 20's white coat, brought in from the edge, worked.

Every prop in that corpus was **hand-carried**. So `FROM_FRAME_EDGE` came to mean two things at
once:

1. *where* the object comes from — outside the frame, which is what V10 checks; and
2. *what* brings it — a hand, which V10 never checked and never needed to.

Nothing in 23 clips ever needed those two apart, so the conflation cost nothing and left no
mark. It is not a latent bug in the reference film; it is a vocabulary that was complete for
the films it was built from.

## The change

`Prop` gains one field:

```python
carried_by_hand: bool = True
```

`True` — the default — keeps every existing spec compiling the exact sentence it compiled
before. `False` renders the arrival with no carrier invented:

> Loose printed pages and thick spiral-bound study manuals … enter the frame from its edges and
> keep moving.

**V10 is deliberately untouched.** It keys on `entry`, and `entry` still answers the only
question V10 asks: is this object outside the immutable first frame. Who carries it is a prose
decision, so it belongs to the compiler — the same split `Occluder` already uses, where the
planner picks the device and S5 owns the words.

## What this does not license

A prop set to `carried_by_hand=False` still may not be described as *already present*. That is
clip 19's failure and `entry` still refuses it. This field changes who brings the object in, and
nothing else.

## Companion spec change, for the record

The same clip needs `ConstraintSet(no_autonomous_object_motion=False)`. That flag emits
"Objects are only ever moved by hand; nothing moves on its own." — the direct contradiction of a
shot whose subject is paper in the air. No contract change is needed for it; it is a per-clip
choice that already exists. Checked before flipping it: QC metric 7 (object lock) measures only
when the spec names a `LockRegion`, so a clip claiming no lock is suppressed and the ladder's
`object_lock.assert_lock` rung cannot fire to turn the flag back on against correct work.
