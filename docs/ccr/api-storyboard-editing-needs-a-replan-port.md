# CCR — the storyboard editor needs a re-plan port and a device catalogue on the read model

- **Filed by:** S9 (api), 2026-08-20
- **Affects:** `src/pfs_planning/planner.py` (`FilmPlanner.plan`, `PlanRequest`),
  `src/pfs_planning/devices.py` (`DEVICE_LIBRARY`), `src/pfs_contracts/domain/enums.py`
  (`DeviceFamily` docstring)
- **Asks for:** nothing breaking. Two additive things from S4 and one docstring correction from S1.
- **Status:** OPEN. S9's side is built and green against a local bridge; both bridges are marked in
  code and named below.

## What was built, and the one seam it needs

`PUT /projects/{projectId}/storyboard` (`editStoryboard`) implements `AC-M2-17`/`AC-M2-18`: the user
reorders the photos and picks the transition per join, and saving **re-plans** and returns the new
route, its advisories and its re-priced quote.

The API cannot plan and must not (`docs/08 §3`: *"Must not touch: pipeline internals"*). So the
re-plan is a port — `pfs_api.repositories.Replanner` — whose one method is:

```python
def replan(self, scope: TenantScope, current: StoryboardRecord, edit: StoryboardEdit)
    -> StoryboardRecord
```

`StoryboardEdit` carries `photo_order: list[str]` and `join_choices: list[JoinChoiceRecord]`, which
are `PlanRequest.photo_order` and `PlanRequest.join_choices` field for field — including the thing
that matters most, **a join keyed by `(from_photo, to_photo)` and never by clip ordinal.** Wiring
S4 behind this port in Wave 3 is a `PlanRequest` construction and a `FilmPlan -> StoryboardRecord`
projection; nothing in the HTTP layer changes.

**Ask 1 — the composition root builds the real adapter.** `Container.replanner` currently defaults
to `pfs_api.memory.LocalReplanner`. `pfs_pipeline` owns knowing both names, so the adapter belongs
there rather than in either section.

## Ask 2 — `StoryboardRecord.devices`, produced by S4

The editor has to render the list of transitions the user may choose from, with enough per device to
show a warning. That is `DEVICE_LIBRARY`, which is **measured** data: the three risk columns are
numbers from making one film. The API therefore must not hold a second copy of it — `devices.py`'s
own rule, *"a row cannot disagree with it"*, applies across sections as much as within one.

So `StoryboardRecord` gained `devices: list[DeviceOptionRecord]`, and the API projects it verbatim
onto `Storyboard.devices`. A `DeviceOptionRecord` is `device_id`, `family`, `warning`,
`occluder_kind`, `identity_safe`, `banned`, the three risk levels, and `requires`.

Two of those fields are not derivable from `Device` as it stands and are the actual ask:

* **`warning`** — plain language for a person deciding ("two OUTDOOR locations cannot be joined by
  walking through a door"). `Device` has no such field. It must be authored by whoever owns the row,
  because a warning the API composed would be this section holding an opinion about a transition.
* **`requires`** — `SourceRequirement` values as plain tokens, so a client can say *why* a device
  may not fit a pair without importing S4's enum.

Until then, `LocalReplanner` fills the field in from `_BRIDGED_DEVICE_CATALOGUE`, a mirror of ten
rows carrying **only** the id, family, occluder kind, identity-safety and a warning. The risk
columns are deliberately left at their defaults rather than copied, precisely so the bridge cannot
disagree with the measurements. Delete `_BRIDGED_DEVICE_CATALOGUE` when this ask lands.

## Ask 3 — `DeviceFamily`'s docstring still says the banned families are unselectable

`src/pfs_contracts/domain/enums.py`, on `PARTICLE` / `EFFECT`: *"Never selectable."* That predates
the owner's 2026-08-20 decision, which is the opposite (`AC-M2-18`, and the CCR it settled §4):

> *Every device is selectable, warnings and all. Includes the two `BANNED_DEVICE_FAMILIES` rows
> (`confetti_particles`, `light_bloom`): they produce the dissolve the owner rejected four times, so
> they carry the loudest warning in the product — and they are still the user's to pick.*

`BANNED_DEVICE_FAMILIES` itself is still exactly right — as *the definition of what carries the
loudest warning*, which is how `Device.banned` and now `DeviceOption.banned` read it. Only the
docstring's verdict is stale, and a comment that contradicts the shipped behaviour is the kind of
thing the next reader believes. Contracts-owned text, so it is reported rather than edited.

## Two limits of the bridge, so nobody mistakes them for the design

`LocalReplanner` is a fake standing in for S4, and it is **poorer** than reality rather than easier
— the direction that matters. Both limits vanish when Ask 1 lands:

1. **It cannot re-run `validate_static`**, which needs `PhotoFacts` the API does not hold and should
   not. So the only objection it raises is the one clause that reads the *family alone*: V1's ban on
   PARTICLE/EFFECT (`rules._v1`, first branch, before it looks at the occluder). Every other rule's
   verdict — V2's missing occluder on a setting change, V7's variety, V8's identity change — arrives
   with the record once S4 is behind the port. `advisories` and `needs_acknowledgement` are already
   on the wire and already rendered, so this is a data gap, not a contract gap.
2. **It clears `occluder`, `beat` and `compiled_prompt` on a join the user changed**, rather than
   carrying prose written for a different transition. S5 owns every word a model reads, and a beat
   line describing the coat that is no longer there would be a lie on the screen.

## One decision S9 made that is not in `AC-M2-17`, and is now `AC-M2-22`

**Editing is refused with 409 once Gate B has been approved.** Editing is free (`AC-M2-06b`), and
approval is where free access ends because approval is the commitment to spend. A free write that
stayed open *after* approval would let a user change the film they are already committed to buying
without re-quoting it — the approved ceiling was priced from that exact route. Rejecting Gate B
costs nothing and reopens the editor, so the way back is one call and no money.
