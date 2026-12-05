# PFS — Policy, Safety & Privacy

The reference project's rules weren't preferences — they were the difference between a film the company
could show and one that would have caused a real incident. This is a product surface, and for enterprise
buyers it is probably the *primary* one.

---

## 1. What the platform does, and what it merely reports

**Revised 2026-08-20, by product decision. This section previously listed five "invariants —
enforced always, not configurable by anyone", three of which were content prohibitions. It was
wrong, and the reason needs to survive here because it will be re-litigated:**

> **We are not the model. We only use it.**

The provider enforces its own terms on every request we forward. A content gate on our side can
therefore only ever refuse something the model was *willing* to generate — it removes capability
from our user and protects nobody. So the product does not ban, does not refuse, and does not
decide on the user's behalf.

**What the platform still does unconditionally — neither of which blocks a request:**

| Commitment | What it actually does |
|---|---|
| Uploader attests to rights + consent (§4) | **Records** that someone asserted they hold rights to these likenesses. It inspects nothing and rejects nothing. Kept because the input is photographs of identifiable people who are usually not the buyer, and that record is what protects **the buyer** later. |
| Output carries provenance metadata (§5) | Labels generated video as generated. Additive; forbids nothing. |

**What became advice.** The three former prohibitions — never fabricate a face, never fabricate
speech, never depict a real person degradingly — are now **findings, not gates.** Every detector
is kept, because the detection was always the valuable half: knowing that a prompt asks a real
colleague to speak, or that an output frame shows a face absent from every source photo, is
information the user wants *before* spending money. It is reported at the gate with its evidence,
at DEGRADING or COSMETIC severity, and a human decides. `V6` still measures speech in a plan; it
no longer refuses one.

The same reversal applies to the twelve planner rules: **all of V1–V12 are overridable** at Gate B
with a recorded justification. They encode what went wrong while making *one* film. That is worth
telling someone; it is not worth refusing over. Since overriding is always available, the recorded
reason is the entire audit trail — which makes it matter more, not less.

**Tenant policy packs — configurable, and empty by default.**

A bare `PolicyPack()` excludes nothing, bans nothing and imposes no tone. The pack below is an
**example of one tenant's choices, not a default** — and that distinction is the other half of
the 2026-08-20 revision. These entries used to be `PolicyPack`'s field defaults, which took a
kosher dairy company's brand rules and applied them to every customer of the product. Presets
(`CELEBRATION_FILM`, `BRAND_DAIRY`) are now offered and chosen; choosing none is a valid
configuration.

```yaml
policy_pack: dairyco-brand         # a CHOICE, not a default
  exclusion_topics:              # → stage ③ curation
    - memorial | remembrance | holocaust
    - military_visit
    - medical | safety_drill | cpr | hazmat
    - sensitive_health_cause     # e.g. awareness events
    - ceremony_somber
  content_bans:                  # → stages ⑧ prompt constraints AND ⑩ output verification
    - non_kosher_food            # meat+dairy together, pork, shellfish
    - competitor_brands
    - alcohol
  product_handling:
    forbid: [dropped, slammed, crushed, thrown, spilled, wasted]
    require: [poured, raised, toasted, presented, set_down_gently]
  person_rules:
    no_mockery: true
    warm_tone_only: true
  composition:
    subject: people
    max_effect_seconds_per_transition: 1.0
  text:
    latin_caps_only: true
    min_resolution_for_text: max
```

Every one of those lines traces to a real rejection. `non_kosher_food` exists because a generated
cheeseburger was rejected on two grounds at once — kosher, and *Dairyco is a dairy company*.

---

## 2. Curation is the highest-risk automated step

Not generation. **Curation.**

The reference folder contained, mixed in with party photos: Holocaust Remembrance Day, Memorial Day, an
IDF unit visit, CPR and hazmat drills, and a breast-cancer awareness event. A "pick the best photos"
ranker would happily place any of them between two party shots — set to *Unstoppable*.

Design consequences:

1. **Surface, don't decide.** ~~Conservative bias: ambiguous tone ⇒ exclude.~~ *(Revised
   2026-08-20.)* An ambiguous tone is now **included and flagged**, not excluded. Excluding a
   user's own photo because our vision model was unsure about it is the product overruling its
   user on a guess — and the old cost argument only worked from the platform's side of the table.
   From the user's side, a photo silently dropped is a decision they never got to make. Flag it,
   say why, and let them look.
2. **Tone classification is a first-class VLM output**, not a derived score. Its job is to *tell*
   the user what it saw. Whether a tone excludes anything is the active `PolicyPack`'s call —
   `EXCLUDING_TONES` belongs to the `CELEBRATION_FILM` preset, not to the platform. A documentary
   or a memorial film wants the opposite.
3. **Gate A is not skippable for a new tenant.** Offer "remember my approvals" over time, never
   "auto-publish from an unreviewed folder".
4. **Flags are explained** — "excluded: appears to be a memorial ceremony" — so the user can override
   knowingly. Overrides are recorded (`policy_flag.overridden_by`).

**Recommendation, stated plainly:** never ship a fully unattended photos-in → film-out flow. The
marketing appeal is obvious and the tail risk is severe. Gate A costs the user 30 seconds.

---

## 3. Verify the *output*, not just the input

The cheeseburger was **never requested**. The prompt said "burger box"; the model rendered the contents,
and the contents violated policy. Prompt-side constraints are necessary and insufficient.

So stage ⑩ metric 9 re-checks sampled frames of every generation against the tenant's content bans.
Costs a few VLM calls per clip — negligible against $0.13/s of generation.

The successful mitigation pattern is worth encoding: when a source photo contains a policy-risky object,
**don't render its interior** — *"the box stays shut throughout and its contents are never visible."*

---

## 4. Consent and personal data

This system generates video of **real, identifiable people** from photos they didn't necessarily know
would be animated. Under GDPR (and Israeli privacy law) this is processing personal data, and the output
is synthetic media of an identifiable person.

Required:

| Requirement | Implementation |
|---|---|
| Rights attestation at project creation | blocking checkbox + recorded `ConsentRecord` (who, when, scope, IP) |
| Lawful-basis documentation | tenant-level record; for employers, typically legitimate interest + internal notice, **not** consent-by-default |
| Per-person opt-out | face-cluster → "remove this person" → re-curate and re-render affected clips |
| Sub-processor disclosure | **the video model vendor receives the photos.** This must be named in the DPA and in user-facing copy |
| Data residency | tenant-selectable region; note that the model vendor's region may differ — disclose it |
| Retention + hard delete | `03 §2`; delete must purge originals, anchors, generations, renders, and warehouse rows |
| No training on tenant data | contractual with the model vendor; verify per provider before adding it to the router |

**The sub-processor point deserves emphasis:** photos of employees leave your cloud and go to a
third-party generation API. That's a disclosure obligation, and for some enterprise buyers a blocker.
It's also an argument for supporting **bring-your-own-model-key** and for preferring providers billed
through the tenant's own cloud (`06 §4`), where the data-processing terms may already be in place.

### Drive ingest — don't oversell it

"Connect a Drive folder so we don't have to host anything" is appealing but **does not avoid
processing**: anchors must be cropped, re-encoded, and uploaded to the model API. Files *are* downloaded.

Honest design: read-only OAuth (`drive.readonly` or picker-scoped) → transient working set in object
storage → **originals deleted after N days**, anchors and renders retained. Say exactly that in the
privacy copy. What Drive ingest genuinely removes is upload friction and long-term custody of originals —
not processing, and not the model-vendor disclosure.

---

## 5. Provenance

Films built this way are synthetic media of real people. Attach **C2PA** content credentials to every
render: generated-by, model(s) used, source-photo count, timestamp. Optional visible watermark by plan
tier; provenance metadata is **not** optional and shouldn't be a paid feature.

---

## 6. Abuse

The same pipeline that makes a warm company film makes a convincing fake of anyone whose photos you can
obtain. Mitigations: rights attestation, the two fabrication invariants (§1), rate limits, output
provenance, retention of prompts and outputs for investigation, and a reporting path. Note honestly that
attestation is a deterrent and an audit trail — not a control.
