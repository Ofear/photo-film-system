# CCR — analysis: vision/policy contract gaps

**Filed by:** S3 · Analysis & Curation
**Against:** `src/pfs_contracts/` (S1)
**Status:** **RESOLVED** by S1 — findings 1, 2 and 4 applied to contracts; finding 3 satisfied
differently (see below). S3 has swapped onto the real types; no local adapter remains.

Four findings, all additive. None blocks S3; each one is a place where a local adapter
exists today and should become an import once S1 lands the change.

---

## 1. No policy protocol, and no policy fake — but Wave 1 sections are told to consume one

`docs/08 §3` gives S3 "consumes `policy/` via protocol (fake in Wave 1)", and S11's brief says
it "supplies verdicts; S3 applies them". There is no `PolicyEngine` (or similarly named)
protocol in `contracts/protocols/`, and `contracts/fakes/` ships no policy fake, so there is
nothing to consume. Without a shared shape, S3 and S11 will each invent one and Wave 3
integration becomes a rewrite rather than a swap.

**Minimal change** — add to `protocols/`, plus a fake:

```python
@runtime_checkable
class PolicyEngine(Protocol):
    pack_id: str
    def evaluate_photo(self, analysis: AssetAnalysis) -> tuple[PolicyFlag, ...]: ...
```

and a `PolicyFlag` value object in `domain/values.py` matching the `policy_flag` table in
`docs/03 §1` (`rule_id`, `severity`, `reason`, `auto_excluded`, `overridden_by`).

**Affected:** S3 (consumer), S11 (implementer), S9/S10 (Gate A renders the flags).

**Local adapter meanwhile:** `pfs_analysis/policy_port.py` defines the protocol above and a
`TopicPolicyEngine` stand-in. Curation depends on the protocol only, so replacing the
stand-in with S11's engine is a one-line change at the call site.

---

## 2. `tone` has fixed values in `docs/03` but no enum in `domain/enums.py`

`asset_analysis.tone` is specified as `celebratory | neutral | somber | ceremonial |
clinical`, and `VisionProvider`'s docstring calls tone "a first-class output". But there is
no `Tone` enum, so the value that decides whether a memorial photo can enter a celebration
film is currently a bare `str` crossing a section boundary — exactly the situation
`enums.py`'s own docstring warns about ("an undefined enum is how twelve teams end up with
twelve incompatible definitions").

**Minimal change:** add `Tone` to `domain/enums.py` with those five values **plus
`UNKNOWN`**, and a `NEVER_ALLOWED_TONES` frozenset alongside `BANNED_OCCLUDERS`.

`UNKNOWN` is the load-bearing part of the request. "The model did not classify this" and
"the model classified this as ordinary" must not collapse into `neutral`: `neutral` is
permitted in a celebration film, and mapping an unrecognised tone onto it is precisely how a
memorial photo gets included. S3 treats `UNKNOWN` as ambiguous, and ambiguous excludes
(`docs/05 §2.1`).

**Local adapter meanwhile:** `pfs_analysis.schema.Tone`.

---

## 3. There is no `AssetAnalysis` contract type, so stage ②'s output has no shared shape

`docs/03 §1` specifies the `asset_analysis` row and `docs/02 §2` gives
`VisionProvider.analyze(image, schema) -> dict`, but nothing in `contracts/domain/` names
the result. Consequently S3 hands S4 a section-local type. `PhotoFacts` covers only the
subset V2/V4/V8 read (setting, people, objects) — it carries no `tone`, no `activity`, no
`on_image_text` and no quality, so it cannot be the transport for Gate A or for the planner's
device fit ("requires in source", `docs/02 §5`).

**Minimal change:** add `AssetAnalysis` to `domain/values.py` mirroring the table, with
`PhotoFacts` derivable from it (`AssetAnalysis.to_photo_facts()`).

**Local adapter meanwhile:** `pfs_analysis.schema.PhotoAnalysis`, which already exposes
`to_photo_facts()` so S4 only ever sees a contract type.

---

## 4. `VisionProvider` and `LLMProvider` have no conformance suite

`conformance/` ships `VideoModelConformance`, `StorageConformance` and `QueueConformance`.
AC-C-01 requires *every* protocol to have a fake that passes its own suite, and AC-C-07
requires each real implementation to pass the same suite as the fake — so the two protocols
S3 and S5 depend on are currently unenforced. Related: `FakeVisionProvider` exposes a
`people()` method that the protocol does not declare, so a section could build against a
method no real adapter is obliged to implement.

**Minimal change:** add `VisionProviderConformance` and `LLMProviderConformance`
(determinism, id present, response keys ⊆ schema properties, tolerates an unreadable image),
and either declare `people()` on `VisionProvider` or drop it from the fake.

**Local adapter meanwhile:** `tests/analysis/test_vlm.py::VisionProviderContract`, which
`FakeVisionProvider`, `LLMVisionProvider` and `CachingVisionProvider` all run. It is written
to be lifted into `conformance/` as-is.

---

## Also noted, no change requested

`docs/10-ACCEPTANCE-CRITERIA.md` should gain a criterion for the two-layer exclusion design
(policy verdicts *and* an independent tone gate, so a policy-pack vocabulary gap cannot
become a false negative on AC-G-08). S3 owns no `docs/*.md` other than this directory, so
the edit is left to whoever owns that file; the behaviour is asserted in
`tests/analysis/test_corpus.py::test_a_policy_pack_gap_does_not_become_a_false_negative`.


---

## Resolution (S1 applied, S3 adopted)

| Finding | Landed as | S3 now |
|---|---|---|
| 1. policy protocol + fake | `protocols.PolicyEngine`, `values.PolicyFlag`, `fakes.FakePolicyEngine`, `conformance.PolicyEngineConformance` | imports all four; `policy_port` re-exports and defines no protocol. `TopicPolicyEngine` kept as a second stand-in and it passes `PolicyEngineConformance` |
| 2. `Tone` enum | `enums.Tone` + `EXCLUDING_TONES`, **no `UNKNOWN` member** | local enum deleted; `PhotoAnalysis.tone: Tone \| None`, `parse_tone` returns `None` for anything unmappable |
| 3. `AssetAnalysis` type | not added; `PhotoFacts` gained `tone`, `caption`, `topics`, `text_in_image` instead | accepted — the engine screens `PhotoFacts`, so `PhotoAnalysis.to_photo_facts()` is now the single hand-off and no section-local type crosses a boundary. `PhotoAnalysis` stays internal as the `asset_analysis` row |
| 4. vision conformance | not yet added | `tests/analysis/test_vlm.py::VisionProviderContract` still local, still written to lift into `conformance/` as-is |

**Semantic honoured:** `tone is None` means unclassified and excludes. It is enforced in three
places, on purpose — `parse_tone` never guesses, `TopicPolicyEngine` flags
`tone_unclassified`, and `curation`'s tone gate excludes on `None` independently of any
engine. Analysis maps raw vision output onto the enum and **never raises** while doing it: a
surprising VLM label costs one photo, not a running film.

**Two consequences worth recording:**

1. `ANALYZER_VERSION` is now `"2"`. `topics` was added and an unmappable tone became `None`
   rather than a local `UNKNOWN`, so v1 and v2 `asset_analysis` rows are not comparable —
   which is exactly what the per-`analyzer_version` row in `docs/03 §1` exists for.
2. `FakePolicyEngine`'s default `excluded_topics` omits `sensitive_health_cause` and
   `ceremony_somber`. A consumer that accepts the default leaks image50 — a celebratory,
   0.96-quality breast-cancer awareness walk. Not filed as a change request, because
   constructing the engine from the tenant's pack is the correct wiring; recorded here and
   pinned by `test_corpus.py::test_the_contract_fake_must_be_driven_by_the_tenant_pack` so it
   cannot regress into a false negative silently.

### Still open, not requested

Finding 4 (`VisionProviderConformance`, `LLMProviderConformance`, and the undeclared
`FakeVisionProvider.people()`) is unaddressed. Low urgency for S3 — the local contract covers
this section's providers — but AC-C-01 is not satisfied while it stands.
