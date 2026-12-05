# CCR — `PolicyPack` carries ids without reasons or lexicons

**Filed by:** S11 · Policy & Safety
**Contract:** `src/pfs_contracts/domain/policy.py::PolicyPack`
**Status:** **RESOLVED** by S1 (was deferred) — `ExclusionTopic` and `ContentBan` promoted into `domain/policy.py` with your shapes, as `str | Model` unions so every existing pack still constructs. `topic_id()`/`ban_id()` normalise. Retire the projection in `PolicyPackSpec.to_contract()` at your convenience but KEEP the equality assertion until you do.

**S11 follow-up:** consumed. `src/pfs_policy/packs.py` imports and re-exports the contract's
`ExclusionTopic`/`ContentBan` and no longer defines its own; the lexicons pass through
`to_contract()` whole. The projection is **not** retired and the drift assertion is kept, per
instruction — `HandlingRule.forms`, `allowed_tones` and `description` still have no contract
home, which is `docs/ccr/policy-handling-rule-needs-forms.md`. The assertion is now
"ids match `BRAND_DAIRY`, every other field equal on the nose", because strict equality can no
longer hold once the rules arrive enriched.

## What's wrong

`PolicyPack.exclusion_topics` and `content_bans` are `tuple[str, ...]` of bare ids
(`"memorial"`, `"non_kosher_food"`). Two documented requirements need more than an id:

1. **Explained flags.** `docs/05 §2.4` requires the user to see *"excluded: appears to be a
   memorial ceremony"* so an override at Gate A is a knowing act. The reason string has to
   live with the topic, not in whichever section renders it.
2. **Output verification.** `docs/05 §3` re-checks sampled frames against the tenant's
   content bans. That needs a detection lexicon per ban, including the co-occurrence case:
   neither beef nor cheese is banned alone, and a cheeseburger is both — so
   `non_kosher_food` cannot be enforced from its id.

`ProductHandling.forbid` has the same shape problem: `"crushed"` alone does not match
"crushes", "squashed" or "stomped on".

## Minimal change

Additive: allow the tuples to hold either a `str` or a small model —
`ExclusionTopic(id, reason, keywords, tones)` and
`ContentBan(id, reason, phrases, combinations)` — with a bare string still valid and meaning
"id only, no lexicon". Nothing existing breaks and `CONTRACT_VERSION` does not need to move.

## Affected

S3 (curation consumes the reasons), S5 (prompt constraints), S7 (output verification),
S10 (renders the flag text at Gate A).

## What S11 is doing meanwhile

`src/pfs_policy/packs.py` defines the richer `PolicyPackSpec` (YAML-authored) and
`PolicyPackSpec.to_contract()` projects it down. `reference_pack().to_contract()` is asserted
equal to `BRAND_DAIRY` in `tests/policy/test_packs.py`, so the adapter cannot drift from the
contract silently.
