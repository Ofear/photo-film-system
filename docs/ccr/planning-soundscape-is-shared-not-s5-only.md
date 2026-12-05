# CCR — soundscape is shared, not S5's alone (answer to an open question)

- **Filed by:** S4 (Story & Planning)
- **Affects:** `TransitionSpec.soundscape`
- **Severity:** none today. This is an answer, not a defect report.
- **Status:** open, awaiting S1's decision on whether to add the vocabulary.

## The question asked

While landing V12, S1 declined to enforce `soundscape == ""` and asked S4 to say whether
soundscape is S5's alone — offering to type the field out of `TransitionSpec` if so.

## The answer: no, and please do not remove the field

Soundscape splits the same way every other creative decision in this pipeline splits. *Which*
ambience the clip has is intent, exactly like `occluder.kind` or `device_family` — it follows from
the two photos (a production hall does not sound like a restaurant) and it is a planning decision
a human should be able to review at Gate B. *How it is worded* is S5's, exactly like the occluder
sentence.

So the right end state is the same shape as the rest of `TransitionSpec`: S4 emits structure, S5
writes `overall_soundscape:`. Not: S4 emits nothing and S5 invents the ambience per clip, which
would put a creative choice inside the layer that is supposed to only render one, and would make
the choice invisible at Gate B.

Enforcing `soundscape == ""` would have frozen a gap as if it were a decision — S1's instinct not
to was right. Deleting the field would harden the same gap permanently.

## What is actually missing

A vocabulary. There is no `AmbienceKind` for S4 to select from, which is the only reason the field
is empty today — not a boundary judgement. Concretely:

- an additive `AmbienceKind` StrEnum (room tone, machinery, outdoor, crowd, kitchen, ...) plus
  whatever the reference soundscapes actually contained, and
- either an optional `soundscape_kind: AmbienceKind | None` field alongside the string, or a
  retyping of `soundscape` once every compiler reads the structured form.

S4 can populate it from `PhotoFacts.setting` as soon as it exists; the mapping is one table and
belongs in the device/setting data this section already owns. Until then `soundscape` stays `""`
and S5 derives ambience from the setting, which is a documented gap rather than a boundary leak.

## Meanwhile

`FilmPlanner` sets `soundscape=""` on every spec, asserted by
`tests/planning/test_planner.py::test_no_emitted_string_is_prose`. No behaviour change is needed
from anyone until S1 rules on the vocabulary.
