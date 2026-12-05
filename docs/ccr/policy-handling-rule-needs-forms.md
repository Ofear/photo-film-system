# CCR — `ProductHandling.forbid` needs surface forms

**Filed by:** S11 · Policy & Safety
**Contract:** `src/pfs_contracts/domain/policy.py::ProductHandling`
**Status:** open — invited by S1 when the lexicon CCR landed; S11 has now used the shape long
enough to recommend it

## What's wrong

`ProductHandling.forbid` is `tuple[str, ...]` of ids: `("dropped", "slammed", "crushed",
"thrown", "spilled", "wasted")`. Ids name conclusions, and none of them match the prose or the
frame captions they have to catch:

| id | text that must be caught but is not |
|---|---|
| `crushed` | "a yogurt cup **crushed** underfoot" ✓ — but "**crushes** the carton", "**squashed** flat", "**stomped on**" ✗ |
| `slammed` | "**slams** it down", "**bangs** the bottle **down**" ✗ |
| `dropped` | "it **slips from the hand**", "**falls to the floor**" ✗ |
| `wasted` | "**poured down the drain**", "**dumped out**" ✗ |

This is the same defect the lexicon CCR fixed for `exclusion_topics` and `content_bans`, and it
matters in the same place: the ban is checked on prompts *and* on sampled frames, and a frame
caption uses whatever verb the classifier picked, not the tenant's id.

## Minimal change, mirroring what already landed

```python
class HandlingRule(BaseModel):
    id: str
    forms: tuple[str, ...] = ()      # surface forms; empty means "match the id"

HandlingRuleSpec = str | HandlingRule

def handling_rule_id(rule: HandlingRuleSpec) -> str: ...
```

…and `ProductHandling.forbid: tuple[HandlingRuleSpec, ...]`. Additive by the same argument: a
bare string stays valid, so `BRAND_DAIRY` and every existing pack construct unchanged.

The shape is `src/pfs_policy/packs.py::HandlingRule`, in use since the section was built. The
only thing S11 would add on promotion is `ProductHandlingSpec.reason`, so the flag can say
*"the product is never dropped, crushed, slammed or wasted"* rather than restating the id.

## Affected

S5 (prompt constraints), S7 (metric 9 on frames), S11. One consumer today, which is why S1 held
it; the second consumer appears the moment output verification runs on real clips.

## Why it matters that this is the last one

`HandlingRule.forms`, `allowed_tones` and `description` are the entire remaining delta between
`PolicyPackSpec` and `PolicyPack`. Promote these three and `PolicyPackSpec.to_contract()` can be
deleted outright rather than kept as a projection — and with it the drift assertion that has
been standing in for a shared type.

`allowed_tones` is the more interesting of the other two: it is what makes an unaccepted tone a
*pack* decision (`somber` is excluded for the dairy tenant, correct for the remembrance tenant)
while an *unclassified* tone stays a platform rule. `warm_tone_only: bool` cannot express that,
because it cannot say which tones are warm.
