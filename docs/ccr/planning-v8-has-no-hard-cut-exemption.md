# CCR — V8 has no `HARD_CUT` exemption

- **Filed by:** S4 (Story & Planning)
- **Affects:** `src/pfs_contracts/validation/rules.py::_v8`, docs/02 §3 (V8 row), docs/04 repair ladder
- **Severity:** blocks a legitimate plan; the planner currently escalates where it should cut
- **Status:** **RESOLVED** by S1 (commit 2add13c) — one-line HARD_CUT exemption added to `_v8`, matching V1/V2/V3. Delete the `PlanningInfeasible` escalation path for this case.

## What's wrong

V1, V2 and V3 all begin `if spec.role is ClipRole.HARD_CUT: return None`. V8 does not:

```python
def _v8(spec, ctx):
    a = {p.descriptor for p in ctx.from_facts.visible_people}
    b = {p.descriptor for p in ctx.to_facts.visible_people}
    if not a or not b or a & b:
        return None
    if spec.device_family not in IDENTITY_SAFE_FAMILIES:
        return "...morphs them in view..."
```

So a `role == HARD_CUT` clip between two photos holding different people is a BLOCKING
violation, even though a hard cut is by definition the one case where nothing is morphed in
view. V8's stated evidence is clip 11's *in-view morph* — 0.8s of headless bodies. A cut has
no in-between frames to erase a head in.

## Why it matters to planning

Identity changes are the one situation where V8 narrows device choice from eight families to
two (`CONTINUOUS_TRAVEL`, `OBJECT_OCCLUSION`), and `CONTINUOUS_TRAVEL` additionally requires
two different interior locations. Combined with V7's 3-clip window, **a route with more than
two consecutive identity changes is unplannable**: the second consumes `OBJECT_OCCLUSION`, the
window blocks it for three clips, and the third has nothing legal left.

The natural answer — and the one the reference film used, twice — is to **cut**. The cut-to-black
at 0:36 and the bumper cut were exactly this. The planner cannot take it, because the cut would
itself be a V8 violation.

## Minimal change

Additive, non-breaking, one line, matching V1/V2/V3:

```python
def _v8(spec, ctx):
    if spec.role is ClipRole.HARD_CUT:
        return None
    ...
```

## Outcome, measured

An identity change now has three options rather than two: `OBJECT_OCCLUSION`,
`CONTINUOUS_TRAVEL`, and the cut. Verified:

- Two photos with disjoint crowds in one bare room now plan as a HARD_CUT and pass
  `validate_static` clean, where they previously escalated —
  `test_an_unsatisfiable_identity_change_cuts_instead_of_escalating`.
- Three consecutive identity changes plan cleanly **where the corpus also supports travel**
  (i.e. two interior settings) — `test_the_hard_cut_exemption_adds_a_third_option_for_identity_runs`.

**Residual limit, stated rather than hidden:** three consecutive identity changes inside a
*single* setting still escalate. Without a second interior there is no `CONTINUOUS_TRAVEL`, so
the run has only `OBJECT_OCCLUSION` and the cut, and V7's window blocks both by the third pair.
Pinned by `test_a_long_identity_run_in_one_bare_room_still_escalates`. Re-curation is the right
answer there; no further contract change is requested.
