# CCR — `PhotoFacts` has no `tone`

**Filed by:** S11 · Policy & Safety
**Contract:** `src/pfs_contracts/domain/values.py::PhotoFacts`
**Status:** **RESOLVED** by S1 (57ca14f) — `PhotoFacts` gained `tone`/`caption`/`topics`/`text_in_image`, plus a `Tone` enum and `EXCLUDING_TONES`. `tone is None` means unclassified and MUST exclude.

## What's wrong

`docs/05 §2.2` states plainly: *"tone classification is a first-class VLM output, not a
derived score"*, and the conservative-bias rule in §2.1 keys off it — an ambiguous or
unclassified tone must exclude. `PhotoFacts` carries `photo_id`, `setting`, `people` and
`objects`, but no `tone`, no caption and no topic labels, so the single most decisive input
to the highest-risk automated step in the system cannot be passed through the shared type.

`ceremony_somber` in the reference pack is a tone-only exclusion: without `tone` it can only
fire on the keyword fallback, which is exactly the false-negative class `docs/10` AC-G-08
forbids.

## Minimal change

Additive, all optional so no existing construction breaks:

```python
tone: str = ""
caption: str = ""
topics: tuple[str, ...] = ()
text_in_image: tuple[str, ...] = ()
```

## Affected

S3 (produces them), S11 (consumes them), S10 (shows the caption next to the flag).

## What S11 is doing meanwhile

`pfs_policy.curation.PhotoObservation` carries the fields, with
`PhotoObservation.from_photo_facts(facts, tone=..., caption=..., topics=...)` so a caller that
already has `PhotoFacts` supplies only the missing parts. When the contract gains the fields,
that classmethod is the only place to change.
