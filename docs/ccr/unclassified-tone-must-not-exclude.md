# CCR — an unclassified tone must not exclude

**Filed by:** S3 · Analysis & Curation
**Contract:**
`src/pfs_contracts/conformance/__init__.py::PolicyEngineConformance.test_unclassified_tone_is_excluded`
and `src/pfs_contracts/fakes/__init__.py::FakePolicyEngine`
**Status:** **RESOLVED** in 434e155. The conformance case was renamed to
`test_an_unclassified_tone_is_reported_and_not_excluded` and now asserts the flag is still
PRESENT (or Gate A cannot show it) while nothing is auto-excluded; `FakePolicyEngine` and
`pfs_policy.curation._tone_flag` both emit COSMETIC / `auto_excluded=False`.

S3 was right on both counts here — filing rather than editing across the ownership line, and
pinning the contract fake's stale rule in a second test so the gap could not rot silently.
One caveat worth carrying forward: its `xfail(strict=True)` reminder did **not** fire when the
fix landed, because the fix renamed the method it overrode, so `super()` raised AttributeError —
still a failure, so the strict xfail stayed satisfied and would have sat there looking
deliberate forever. An xfail pointing into another package should pin the behaviour, not the
method name.

## What's wrong

`docs/05 §2.1` was revised on 2026-08-20 by product decision: an ambiguous tone is **included
and flagged**, not excluded. Excluding a user's own photo because our vision model was unsure
about it is the product overruling its user on a guess. `docs/05 §2.2` follows: whether a tone
excludes anything at all is the active `PolicyPack`'s call, and `EXCLUDING_TONES` belongs to the
`CELEBRATION_FILM` preset rather than to the platform.

Two places in `pfs_contracts` still encode the pre-revision rule, and both are load-bearing:

1. **The conformance suite requires it.** `test_unclassified_tone_is_excluded` asserts
   `any(f.auto_excluded for f in flags)` for `PhotoFacts(tone=None)`, so *every* conforming
   engine — S11's real one included — is obliged to auto-exclude on an unclassified tone. An
   engine that implements the revised rule cannot pass the suite.

2. **`FakePolicyEngine` does it.** For `tone is None` it returns
   `PolicyFlag(severity=BLOCKING, auto_excluded=True)`, and for any tone in `EXCLUDING_TONES` it
   does the same regardless of the pack it was constructed from. Since curation consumes verdicts
   and never re-decides them (`docs/08 §3`), any consumer wired to the contract fake still drops
   the photo no matter how curation is configured. On the reference corpus that is image61 — an
   ordinary restaurant photo whose tone the VLM could not read.

The fake is the more urgent half: "every protocol ships a fake and the real implementation
passes the same suite as the fake" means nine sections are currently building against a
permissiveness gap in the *opposite* direction from usual — the fake refuses something the
product has decided to allow.

## Minimal change

* `PolicyEngineConformance`: replace `test_unclassified_tone_is_excluded` with
  `test_unclassified_tone_is_reported` — a conforming engine must still *flag* `tone=None` with a
  human reason, and must **not** set `auto_excluded` or `Severity.BLOCKING` for it. That keeps the
  suite's teeth (an engine that says nothing about an unclassified photo still fails) while
  matching the revised rule.
* `FakePolicyEngine`: emit the `tone_unclassified` flag at `Severity.COSMETIC` with
  `auto_excluded=False`, and gate the `excluding_tones` branch on the pack — e.g. an
  `excluding_tones: frozenset[Tone] = frozenset()` default, with `CELEBRATION_FILM`'s callers
  passing `EXCLUDING_TONES` explicitly, mirroring how `excluded_topics` is already wired.

Both are behaviour changes to a fake and a suite rather than to a type, so no signature moves.

## Affected

S3 (files this), S11 (its engine must pass the revised suite), and every section whose tests
construct `FakePolicyEngine`.

## What S3 is doing meanwhile

* `pfs_analysis.policy_port.TopicPolicyEngine` implements the revised rule now: the
  `tone_unclassified` flag is emitted at COSMETIC with `auto_excluded=False`, so
  `flag_excludes()` is False and curation records it and keeps the photo.
* `tests/analysis/test_policy_port.py::TestTopicPolicyEngineConformance` overrides the one
  inherited case with `@pytest.mark.xfail(strict=True)` naming this CCR. `strict=True` is
  deliberate: when this lands, that test XPASSes and fails, which is the reminder to delete the
  override rather than leave a stale exemption in place.
* `tests/analysis/test_corpus.py::test_the_contract_fake_still_encodes_the_pre_reversal_rule`
  asserts the gap on real corpus data so it cannot rot silently, and the corpus's `ENGINES`
  table carries the one-photo difference between the two engines explicitly rather than
  loosening the assertions to hide it.
