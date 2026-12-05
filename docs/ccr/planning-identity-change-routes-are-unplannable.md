# CCR — an identity-change route is unplannable at any corpus quality

- **Filed by:** S13 (integration), 2026-08-20
- **Affects:** `src/pfs_contracts/validation/rules.py::_v7` (`VARIETY_WINDOW`),
  `src/pfs_contracts/domain` `IDENTITY_SAFE_FAMILIES`, `src/pfs_planning/devices.py::DEVICE_LIBRARY`,
  `src/pfs_planning/route.py::order_photos`, docs/02 §3 (V7/V8 rows)
- **Severity:** **blocking for the product's main use case.** An employee celebration film is a
  route of consecutive identity changes almost end to end, and no such route can be planned.
- **Status:** **DECIDED by the owner, 2026-08-20 — see §Decision. Implementation OPEN**
  (`AC-M2-17`…`AC-M2-20`). The chosen answer is none of the four options as posed: **the user
  decides, in an editable storyboard before generating.** Do not relax V7 as a shortcut.

## Supersedes a claim two documents were carrying

`docs/ccr/planning-v8-has-no-hard-cut-exemption.md` closed with a residual limit stated as *"three
consecutive identity changes inside a **single** setting still escalate… Re-curation is the right
answer there; no further contract change is requested."* That understated it, and
`docs/HANDOFF.md` §3 plus `tests/pipeline/test_integration.py` then repeated the understatement in
a stronger form — *"the fix is a better fixture, not looser planning"*.

Measured: it is **not** about one bare room, and **not** about corpus quality. Re-curation cannot
fix it and neither can a better fixture.

## The arithmetic, which is the whole finding

An identity change narrows selection to `IDENTITY_SAFE_FAMILIES`, and the device library holds
exactly two:

| family | identity-safe devices |
|---|---|
| `object_occlusion` | `cloth_billow`, `liquid_flood_drain`, `solid_object_past_lens`, `locked_element_wipe` |
| `continuous_travel` | `walk_through` |

Plus `temporal`, reachable as a deliberate hard cut. **Three families.** `VARIETY_WINDOW` is 3, and
V7 forbids a family used within the last 3 clips. Sustaining a route therefore needs at least
`VARIETY_WINDOW + 1 = 4` available families. An identity change leaves 3, so the route dies on the
**fourth** clip, always, by counting alone. Four occlusion devices do not help: the unit of variety
is the family (correctly — the user rejected four variations of "thing crosses the lens" as one
idea).

## Evidence

Probe: facts deliberately made **maximal** — every `SourceRequirement` satisfied on every pair
(coat, milk carton, steam cloud, crate, glass door, cake, wall clock, logo sign, jug, banner), ten
distinct interior settings cycling so `two_interior_locations` is always met, faces visible
throughout. The only variable is whether consecutive photos hold the same person.

```
FAIL  all identity changes    n=6,12,24,40   dies at clip 2 or 3
OK    same person throughout  n=6   5 clips   {occlusion 2, camera_motion 1, travel 1, environment 1}
OK    same person throughout  n=40  39 clips  {occlusion 10, camera_motion 10, environment 10, travel 9}
```

The failure at n=6, in full — note that **every** identity-safe device was eligible and V7 alone
rejected all of them:

```
clip 3 (p003 -> p004) has no eligible device and a hard cut is blocked too:
  'temporal' used within the last 3 clips (recent: ['object_occlusion','continuous_travel','temporal']);
  candidates were locked_element_wipe (...); cloth_billow (...); liquid_flood_drain (...);
  walk_through (...); solid_object_past_lens (...)
```

Reproduced independently through the real pipeline on **real corpus photos** (24 of the 141 in
`ppt/media/`), which failed the same way at clip 2 — so this is not an artefact of synthetic facts.

## Why the obvious fix is not obviously right

Exempting `HARD_CUT` from V7 the way V8 exempts it was simulated. Two results:

1. The exemption has to be made in `_v7` as well as in `VarietyTracker` — patching only the tracker
   made the planner emit a cut its own validator then rejected (`PlanningError: clip 3 violates V7`).
   That is the planner-looser-than-validator failure `variety.py`'s module docstring warns about.
2. Guarding it with "never two cuts back to back" still leaves routes dead, because the clip before
   the blocked one frequently *had* to be a cut already.

An unguarded exemption means the planner may cut on every clip it cannot device — which is the
slideshow this project exists to avoid. **A cut budget is required if this route is taken.** The
reference film's own number is the honest starting point: it cut **twice in 24 clips (8%)**,
including the cut-to-black at 0:36.

## Options, for the owner rather than for a section

1. **Cut budget + V7 exemption for `HARD_CUT`.** Cheapest, and matches how the reference film was
   actually edited. Needs a measured cap (reference: 8%) and a rule for the residual case where the
   budget is exhausted. Touches `_v7`, the tracker, and docs/02 §3.
2. **Widen `IDENTITY_SAFE_FAMILIES`.** A whip pan fast enough to blur may be identity-safe in fact —
   `camera_motion` is `whip_pan`, risk 0, and the reference film's best-measured clip
   (`clip_17_img15_to_img125`: zero dissolve, zero dead hold, zero frozen tail) is a whip pan. But
   whether its two photos held different people is **not recorded**, so this is currently an
   unmeasured claim. Measuring it means one generation run, not an argument.
3. **Route around it in `order_photos`.** A 141-photo corpus contains multiple photos of the same
   group, so a route that interleaves same-identity pairs with identity changes restores the full
   six-family pool on the non-change clips. Most faithful to "the planner decides the route", but the
   most work, and it constrains the route by a variety rule rather than by story.
4. **Add identity-safe devices to the library.** The scorecard's risk columns are *measurements*, so
   a new row cannot be invented — it costs generation runs.

**Recommendation as filed:** (3) as the real fix, with (1) as the escape hatch when the corpus
genuinely has no same-identity pair left. (2) is worth the one measurement it needs, since it is free
if true.

## Decision (owner, 2026-08-20)

Verbatim: *"Let the user decide? I think we need to let the user to be able to choose if he want the
system to reorder or with specific transition effects like whip pan for example (I assume there are
much more) or the user can arrange the images order and choose the transition effect between each in
a nice UI section before he generate."*

**This is a better answer than any of the four**, because all four were arguments about which
constraint the *planner* should bend. It reframes the planner as a **proposer**: it still produces a
full route and a device for every join, and the user can change any of it in a screen before
spending anything. The same move as the policy reversal — keep every detector, change only the
verdict.

### What it means concretely

1. **Gate B becomes editable, not just approvable.** `getStoryboard` already returns the route, each
   clip's device family, duration, compiled prompt, STATIC verdict and the credit ceiling
   (`openapi.yaml:154`). What it lacks is a way to write back. Add reorder + per-join device choice;
   `approveStoryboard` then commits the *user's* storyboard.
2. **The planner keeps option (3) as its default**, because a screen that opens empty is a screen
   nobody accepts — nobody hand-picks 24 joins. Routing so same-identity pairs sit adjacent is what
   makes the *proposal* good enough to accept unedited (`AC-M2-20`).
3. **`PlanningInfeasible` mostly stops existing** (`AC-M2-19`). Where the planner today escalates to
   a human with nothing to act on, it proposes its least-bad device carrying the warning, and the
   editor is where the human acts. A dead end was never a useful escalation — it is a blocked user.
4. **Every device is selectable, warnings and all** (`AC-M2-18`). Includes the two
   `BANNED_DEVICE_FAMILIES` rows (`confetti_particles`, `light_bloom`): they produce the dissolve the
   owner rejected four times, so they carry the loudest warning in the product — and they are still
   the user's to pick. "We are not the model, we are only using it" applies to our own device library
   too.
5. **V7 and V8 become advisory at the point of a user override**, and stay enforced on anything the
   planner proposes by itself. A rule the planner may not break and the user may is exactly the
   split the policy reversal established.

### Still worth the one measurement

Option (2) — whether a whip pan is identity-safe in fact — is unaffected by this decision and still
free if true: it widens the *proposal's* pool from 2 families to 3 on identity changes, which makes
the default route better for every user who never opens the editor. Deferred to the first smoke test
(owner: generation waits until the system is fully built).

## What this blocks

`tests/pipeline/` — all 10 tests. They cannot be un-skipped by pointing at the real corpus, which is
what `docs/HANDOFF.md` §4 previously said the next step was. The skip reason has been corrected to
point here.
