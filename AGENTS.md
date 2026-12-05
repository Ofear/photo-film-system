# PFS — instructions for any agent working in this repo

Read `docs/00-OVERVIEW.md` first, then `docs/02-INTERFACES.md`. Everything in `docs/` is
evidence-backed by a real 5-day project (`Dairyco-2026.mp4`, 23 clips, MiniMax H3 at 2K) —
treat its numbers as measurements, not opinions, and don't re-derive them.

## Where things are

| What | Where |
|---|---|
| Design set (11 docs) | `docs/` |
| **Acceptance criteria — single source** | `docs/10-ACCEPTANCE-CRITERIA.md` |
| Current state, decision log, next action | `docs/STATE.md` |
| Shared contracts (S1, done) | `src/pfs_contracts/` |
| HTTP contract | `openapi.yaml` |
| Prompt knowledge: what worked and what failed, verbatim | the reference project's prompt playbook (private, not in this repo) |
| Fixture corpus with known verdicts | private fixture corpus (not in this repo) |
| Every prompt ever sent, verbatim | private prompt scripts (not in this repo) |

## Hard rules — do not relitigate

1. **Never fabricate a face.** Only generate a face-visible shot from a photo where that face
   is already clearly visible.
2. **Never fabricate speech.** No animation of a real person appearing to speak. Banned verbs
   live in `validation/banned_verbs.py`. Motivate camera moves with an **eyeline** instead.
3. Rules 1 and 2 are **platform invariants** — not configurable by any tenant, plan or config
   path. See `domain/policy.py::PlatformInvariants`.
4. **A scene change needs a solid opaque occluder in motion.** Light, colour, brightness,
   atmosphere and "the world transforms" are all read as *blending* and produce the
   PowerPoint dissolve the user rejects. This failure was hit four times from four different
   directions.
5. **Never write "settles exactly into the composition of the final reference image."** That
   one sentence caused every freeze. The freeze is idle time: use ≤5s duration, a named
   action per visible person, and an explicit no-hold clause.
6. **Chain from the previous clip's real last frame**, never from the pristine photo. Measured:
   the model honours `first_frame` to ~3.5 but lands on `last_frame` only to ~12.3.
7. **Generation is a paid action.** Attempt-based billing, full pass-through: if the vendor
   charged us, the user is charged. The single exception is a duplicate caused by our own
   stall-race, which we absorb.
8. **Never ship a film unattended.** Gate A (curated set) stays mandatory — the reference
   photo folder held Memorial Day and memorial-ceremony photos alongside party shots.

## Working rules

- **`src/pfs_contracts/` is owned by S1.** Other sections consume it read-only and file a
  Contract Change Request rather than editing it (`docs/08 §1`). Additive changes by default;
  a breaking change bumps `CONTRACT_VERSION` and must be broadcast.
- **One section = one directory. No cross-writes.** Ownership map in `docs/08 §2`.
- **Every protocol ships a fake and a conformance suite**, and the real implementation passes
  the *same* suite as the fake. A fake that's easier than reality is a lie nine sections
  inherit.
- **Update `docs/10-ACCEPTANCE-CRITERIA.md` in the same change as any design decision.** A
  criterion that no longer matches the design is worse than none.
- **Measure, don't eyeball.** A frozen tail looks *great* in a contact sheet; a 41%-frozen
  clip was praised on that basis. Every generation gets numbers.
- No API key is needed except by the model-adapter section. Everything else builds on
  `pfs_contracts.fakes`.

## Commands

```bash
uv venv && uv pip install -e ".[dev]"
.venv/bin/python -m pytest -q
.venv/bin/python -m ruff check .
```

## Two things most likely to be got wrong

1. **The two-phase validation split.** V1–V9 are checkable at Gate B before any spend. V10–V11
   need the *resolved* first frame, which for every clip after the first does not exist until
   the previous clip has been generated. Gate B cannot promise them; they run pre-`submit()`,
   and V10 auto-repairs rather than blocking a film that's already running.
2. **Judging a vapour occluder by peak brightness.** A cloud interior peaks ~201 vs cloth's
   213 and that is *correct*. Judge it on progressive build-up. A naive threshold rejects the
   clip the user called "perfect" — and an engine that rejects correct work is worse than one
   that lets a flaw through.
