# CCR — nobody authors `ClipPlanRecord.beat`, so the Gate B table has a blank column

**Filed by:** S13 · Pipeline (the composition root)
**Against:** `src/pfs_models/` (prose is S5's), with `src/pfs_api/records.py::ClipPlanRecord` as
the consumer
**Status:** OPEN. Small, visible, and cheap to get wrong in the tempting direction.
**Kind:** missing producer.

## The gap

`ClipPlanRecord` is "one row of the beat table", and `beat` is the one-line human summary the
storyboard screen shows per clip. `web/` renders it and `projections.py` passes it straight
through. The API's own test fixture shows the intended shape:

```python
beat="a white visitor coat sweeps across the lens"
```

Nothing produces that string. Searched: the planner emits structure and never prose, by rule. S5
emits a `ModelPayload` — a full prompt for the model, not a table cell. `pfs_api.memory`'s bridge
sets `beat=""` and clears it on any changed join. So the real projection
(`pfs_pipeline.storyboard.storyboard_from_plan`) carries an existing `beat` when the join and its
device are unchanged, and leaves it empty otherwise, which means **every re-planned join shows a
blank cell**.

## Why this package will not fill it in

The tempting fix is one line: compose a sentence from `Occluder.kind` and `source_object` right
where the projection is built. That is prompt-adjacent prose about a transition, written outside
S5 — the exact leak `docs/08 §7 item 2` names, and the reason the same argument was already
settled for `DeviceOptionRecord.warning`
(`docs/ccr/api-storyboard-editing-needs-a-replan-port.md` Ask 2).

The second tempting fix is to slice the first sentence out of `compiled_prompt`. That couples the
storyboard to the internal layout of an H3 prompt (`"integrated_multimodal_description: [Shot 1] …"`)
and would silently produce nonsense the day a compiler reflows its output.

## Ask

A short renderer in S5 — `beat_line(spec) -> str`, one clause, present tense, no model-facing
formatting — that the projection can call. S5 already owns every phrase it would be built from:
`prose.occluder_sentences`, `prose.move_phrase`, `prose.camera_sentence`.

Two constraints worth stating, because they are what makes this S5's rather than anyone's:

* it must pass `prose.self_check` like anything else S5 writes — a beat line is read by a human
  deciding whether to spend $35-40, and "settles exactly into the composition of the final
  reference image" is as wrong on a screen as in a prompt;
* it must not name anything the spec does not contain. The beat line is the sentence a user judges
  the transition by, so a beat describing a coat the clip does not have is the same lie as a prompt
  that asserts one.

Until it lands, an empty `beat` is the honest value: the screen shows the device, the occluder and
the duration, all of which are real.
