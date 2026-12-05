# CCR — S5 refuses to render the two devices the product now says are selectable

**Filed by:** S13 · Pipeline (the composition root)
**Against:** `src/pfs_models/prose.py::occluder_sentences`
**Status:** OPEN. **A film cannot be generated with a device Gate B offers**, so this is not
cosmetic.
**Kind:** contradiction between two sections after a product decision moved only one of them.

## The two statements

The owner, 2026-08-20 (quoted in `docs/ccr/api-storyboard-editing-needs-a-replan-port.md` §Ask 3,
implemented as `AC-M2-18`):

> Every device is selectable, warnings and all. Includes the two `BANNED_DEVICE_FAMILIES` rows
> (`confetti_particles`, `light_bloom`): they produce the dissolve the owner rejected four times,
> so they carry the loudest warning in the product — and they are still the user's to pick.

`prose.occluder_sentences`, unchanged:

> Raises for PARTICLE and LIGHT rather than writing prose for them. V1 already rejects both at
> Gate B; a compiler that would happily render them anyway is a second, silent path back to the
> failure (confetti in clip 12, a light bloom in clip 16).

That reasoning was *right* while V1 was blocking. It is now the only thing still blocking, and it
blocks in the worst place — after the user has chosen, and with no way for the screen to say so.

## Measured

Found by wiring the real `Replanner`. A `JoinChoiceRecord` naming `confetti_particles` for the
film's first join (a segment head, so it is compilable pre-generation) plans fine — the planner
builds the spec, attaches V1 as an advisory and returns it, exactly as `AC-M2-18` asks — and then
`H3KeyframeCompiler.compile` raises:

```
ProseViolation: occluder kind 'particle' cannot hide a scene change: particles leave gaps
between pieces and light is not matter, so both scenes stay visible
```

The same raise is what stage ⑧ will hit at generation time for any film whose user took the
product at its word. `handle_stage_work` turns that into a failed step, three retries, then an
escalation the user cannot resolve (see
`docs/ccr/orchestrator-cannot-apply-an-escalation-decision.md`). So today: **Gate B offers the
device, the editor honours it, and the film dies at compile.**

## Ask

Whoever owns the words decides which of these is the product:

1. **S5 renders it, loudly.** Prose for a particle or light "occluder" that describes what will
   actually happen, with no pretence that the scene is hidden — the user has been warned twice
   (the device's `warning`, then V1's advisory with its evidence) and has pressed "Understood".
   This is what `AC-M2-18` reads as.
2. **The refusal stands and moves forward**, to the planner or to Gate B, so a device that cannot
   be compiled is not offered as selectable. That re-opens the owner's decision, so it needs the
   owner rather than a section.

What must not happen is the current state, where two sections each behave correctly and the user
pays for the disagreement.

## What the pipeline does meanwhile

`storyboard_from_plan` does **not** re-raise. The edit is honoured, the record comes back with the
device, its occluder and V1's objection, and `compiled_prompt` is empty; the reason lands in
`PipelineReplanner.prose_refusals` keyed by clip id. Re-raising would reach `edit_storyboard` as a
422 and refuse a choice the product says is the user's — the product blocking the user again.

Note the type trap that hid this for one commit: `ProseViolation` is a `ValueError`, and a
`ValueError` out of the `Replanner` port *means* "the edit is refused" (`routers/gates.py`). So a
broad `except ProseViolation` and a bare `raise` are both wrong here, and every other prose failure
— `self_check` catching "settles exactly into the composition of the final reference image", for
instance — must still propagate. Pinned by
`tests/pipeline/test_replan.py::test_a_device_s5_will_not_write_prose_for_is_still_honoured`.
