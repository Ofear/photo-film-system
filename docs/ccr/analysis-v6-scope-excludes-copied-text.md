# CCR — V6 does not scan the text sections copy verbatim into a spec

**Filed by:** S3 · Analysis & Curation
**Against:** `src/pfs_contracts/validation/rules.py` (S1)
**Status:** **RESOLVED** by S1 — `_v6` now scans `who` and `occluder.source_object` alongside `action`, strictly. Verified the reported spec passed before the fix and fails after.
**Severity:** the same class as CCR-M-02 (which was found in a clip that shipped)

## What's wrong

`_v6` scans `PersonAction.action` only. Two other fields reach the model as prose, and both
are **copied verbatim out of `PhotoFacts`** — i.e. out of a VLM's word choice, not out of any
section's closed vocabulary:

| Field | Copied at | Reaches the prompt at |
|---|---|---|
| `PersonAction.who` | `pfs_planning/actions.py:137` | `pfs_models/prose.py:507` — `f"{a.who} {a.action}"` |
| `Occluder.source_object` | `pfs_planning/planner.py:187` | `pfs_models/prose.py:456` — formatted into the occluder sentence |

So this passes V6 today:

```python
PersonAction(who="woman answering the phone", action="nodding")
```

`action` is from the sanctioned list, so the rule is satisfied — and the finished prompt
still says *"woman answering the phone nodding"*. Same for an occluder whose
`source_object` came back from the VLM as `"answering machine"`. S4 is not at fault: its
docstring is explicit that `who` is "a descriptor copied verbatim from `PhotoFacts`", which
is the correct division of labour. Nothing between analysis and the API was checking it.

This is CCR-M-02's failure from the other direction. That one was a missing inflection in a
prompt a human wrote; this one needs no author at all — a vision model volunteers the verb.

## Minimal change

Extend `_v6` to scan `who` and `occluder.source_object` alongside `action`:

```python
for action in spec.people_actions:
    for field, text in (("action", action.action), ("who", action.who)):
        if hit := find_banned_verb(text): ...
if spec.occluder and (hit := find_banned_verb(spec.occluder.source_object)): ...
```

Strictly (`allow_negations=False`) — these are fragments, not finished prompts. Severity and
rule id unchanged: V6 is already BLOCKING and non-overridable, which is right, and the repair
hint ("replace the speech verb with an eyeline") applies unchanged to a descriptor.

Cost of not doing it: the check exists only in whichever upstream section happens to produce
the text. Today that is S3, and S3 does it. It stops being true the moment a descriptor is
edited at Gate A (S10), imported from an earlier project, or produced by a second analyzer.

## What S3 already did, so this is defence in depth and not a blocker

`pfs_analysis/speech.py` — the stored `asset_analysis` row keeps the VLM's wording verbatim
(it is evidence) and records hits in `PhotoAnalysis.speech_flags`, while
`to_photo_facts()` trims each descriptor, caption and object at the speech verb, keeping the
leading visual part: `"man in grey t-shirt talking to a colleague"` → `"man in grey t-shirt"`.

Trimming, not substituting: `suggest_replacement` returns a repair hint for a human, and
splicing "laughing" into a description invents a fact about a real person. Cutting only ever
removes a claim. A descriptor that is nothing but speech falls back to a distinct placeholder
rather than to `""`, because an empty descriptor reads to V4 as "nobody visible" and switches
the anti-freeze rule off. 32 tests in `tests/analysis/test_speech.py`; the load-bearing one
asserts that every string S4 may copy out of `PhotoFacts` passes the contract's own
`find_banned_verb`.
