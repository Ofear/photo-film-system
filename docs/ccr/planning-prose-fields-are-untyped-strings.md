# CCR — the S4/S5 boundary is not machine-checkable

- **Filed by:** S4 (Story & Planning)
- **Affects:** `src/pfs_contracts/domain/spec.py`, `domain/values.py`
- **Severity:** degrading. The boundary holds today by discipline, not by type.
- **Status:** **RESOLVED** by S1 (was deferred) — took option 2, not option 1. **V12** now caps planner-emitted strings (≤5 words for an action, ≤8 for a descriptor or `occluder.source_object`), DEGRADING and overridable at Gate B. Caps were measured against your real output — longest action 3 words, longest descriptor 5 — because a rule that flags correct work is worse than no rule. Option 1 was declined: typing `action` to a StrEnum would forbid the group clause the reference prompts rely on. Your local `ActionVerb`/`PhaseKind` stay yours; `ALLOWED_ACTIONS` in the contract remains the source they derive from.

## What's wrong

docs/08 §7 predicts that S4 and S5 will argue over who owns wording, and states the line: S4
emits structure, S5 emits prose. Four fields in `TransitionSpec` are plain `str` and sit exactly
on that line:

| Field | What S4 legitimately has to put there |
|---|---|
| `Occluder.source_object` | a noun phrase from the photos ("white visitor coat") |
| `PersonAction.action` | a non-verbal action |
| `ActionPhase.description` | which beat of motion this is |
| `TransitionSpec.soundscape` | — |

Nothing in the contract distinguishes `action = "nodding"` from
`action = "he nods warmly at his colleague as the light shifts"`. Both validate. V6 catches only
the *speech* failure, not the general leak, so a future planner change (or an LLM-assisted one)
can start writing prose and every test still passes.

## Minimal change

Additive, no breakage:

1. An `ActionToken` / `PhaseKind` `StrEnum` in `domain/enums.py` — `banned_verbs.ALLOWED_ACTIONS`
   is already the list, it is just typed as `tuple[str, ...]`. Then `PersonAction.action` and
   `ActionPhase.description` can be typed to it, and the boundary is enforced by pydantic.
2. A new static rule (V12, appended — never renumbered) asserting that no planner-emitted string
   exceeds a small word count and that `soundscape` is empty at plan time. A word-count rule is
   crude, but "S4 emitted a sentence" is precisely what needs catching, and it is the only
   symptom available.

`Occluder.source_object` must stay free-text — it is a verbatim copy of analysis output and
cannot be enumerated — but it could carry a comment stating that, so the next implementer does
not read it as an invitation to describe.

## How it was resolved, and why the shape is right

Proposal 1 (typing `PersonAction.action` to a StrEnum) was **declined**, correctly: it would have
forbidden the group clause the reference prompts depend on — `covers_group=True` with "stays in
motion" is legitimate phrasing, and closing the vocabulary there would push real prompt text out
of the schema to buy tidiness. `ActionVerb` and `PhaseKind` stay local to S4, deriving from
`ALLOWED_ACTIONS`, with the vocabulary asserted against `find_banned_verb` rather than trusted.

Proposal 2 landed as **V12**: <=5 words for an action, <=8 for a descriptor or
`occluder.source_object`. STATIC, DEGRADING, overridable at Gate B — the right severity, because a
legitimately long descriptor exists ("woman in the white coat by the second tank") and a human is
the right judge of it. The caps were measured against real output rather than picked, which is the
same discipline that kept the vapour pass from being rejected on peak brightness: a rule that
flags correct work is worse than no rule.

## What S4 changed

Nothing needed relaxing — V12 flags nothing the planner emits. Two things were *added*, because
V12 and the widened V6 both bite on text copied out of vision output rather than authored by any
section:

- `devices.is_emittable()` screens an object description before copying it into
  `occluder.source_object`, so a tainted match falls through to a clean one rather than binding to
  it (`"coat the man is talking over"` -> `"white coat"`).
- `actions.partition_descriptors()` splits visible people into nameable and not. An unnameable
  person is covered by the group clause instead of being named, and the plan carries a warning
  saying which descriptor and why. The planner does not rewrite the descriptor — a rewritten
  descriptor no longer describes anybody real, and that is S3's data to fix.

## Prior workaround, now permanent

`pfs_planning.actions` defines `ActionVerb` and `PhaseKind` locally, and every string S4 emits is
either one of their values, `"everyone"`, or a verbatim `PhotoFacts.objects` / `PhotoFacts.setting`
entry. `soundscape` is always `""`. Asserted by
`tests/planning/test_planner.py::test_no_emitted_string_is_prose` and
`tests/planning/test_actions.py::test_no_verb_in_the_vocabulary_can_trip_v6`. That protects this
section; it does not protect the contract from the next one.
