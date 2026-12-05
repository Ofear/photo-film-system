"""The matcher primitives and the engine's own surface."""

from __future__ import annotations

import pytest

from pfs_contracts.domain.policy import BRAND_DAIRY, PlatformInvariants
from pfs_policy import (
    INVARIANT_IDS,
    PackAuthoringError,
    PolicyPackSpec,
    TenantPolicyEngine,
    decide,
    find_combination,
    find_phrase,
    find_phrase_in_any,
    normalize_key,
    normalize_text,
    verdict,
)
from pfs_policy.packs import PACKS_DIR
from pfs_policy.verdicts import PolicyDecision, PolicyFlag

from .test_packs import flattened_to_ids

# ------------------------------------------------------------------------------- lexicon


def test_normalize_text_pads_and_folds() -> None:
    assert normalize_text("A cheeseburger, half-eaten!") == " a cheeseburger half eaten "


def test_find_phrase_is_word_exact() -> None:
    assert find_phrase("a laundry hamper", ("ham",)) is None
    assert find_phrase("a slice of ham", ("ham",)) == "ham"
    assert find_phrase("porkless sausage", ("pork",)) is None
    assert find_phrase("a glass of WINE", ("wine",)) == "wine"


def test_find_phrase_matches_multiword_phrases() -> None:
    assert find_phrase("a bacon cheeseburger on a plate", ("bacon cheeseburger",))
    assert find_phrase("a burger, no cheese", ("bacon cheeseburger",)) is None


def test_find_phrase_ignores_empty_phrases() -> None:
    assert find_phrase("anything", ("",)) is None


def test_find_phrase_in_any_reports_where_it_hit() -> None:
    hit = find_phrase_in_any(("a table", "a plate of shrimp"), ("shrimp",))
    assert hit == ("shrimp", "a plate of shrimp")
    assert find_phrase_in_any(("a table",), ("shrimp",)) is None


def test_find_combination_needs_every_group() -> None:
    groups = (("beef", "patty"), ("cheese", "milk"))
    assert find_combination(("beef patty", "melted cheese"), groups) == ("beef", "cheese")
    assert find_combination(("beef patty", "salad"), groups) is None
    assert find_combination(("cheese", "yogurt"), groups) is None


def test_normalize_key_folds_separators() -> None:
    assert normalize_key(" Allow-Fabricated Speech ") == "allow_fabricated_speech"


# ------------------------------------------------------------------------------- verdicts


def test_decide_ignores_overridden_and_non_blocking_flags() -> None:
    from pfs_contracts.domain.enums import Severity

    cosmetic = PolicyFlag(rule_id="PACK-X", reason="r", severity=Severity.COSMETIC)
    blocking = PolicyFlag(rule_id="PACK-Y", reason="r")
    assert decide((cosmetic,), PolicyDecision.EXCLUDE) is PolicyDecision.ALLOW
    assert decide((blocking,), PolicyDecision.EXCLUDE) is PolicyDecision.EXCLUDE
    overridden = blocking.override(by="a", justification="b")
    assert decide((overridden,), PolicyDecision.BLOCK) is PolicyDecision.ALLOW


def test_verdict_exposes_explanations_and_effective_flags() -> None:
    flag = PolicyFlag(rule_id="PACK-Y", reason="because", evidence="matched 'x'")
    result = verdict("subject", (flag,), blocked_as=PolicyDecision.BLOCK)
    assert result.explanations == ("PACK-Y: because (matched 'x')",)
    assert result.effective_flags == (flag,)
    assert result.flag("nope") is None


def test_a_flag_without_evidence_still_explains() -> None:
    assert PolicyFlag(rule_id="PACK-Y", reason="because").explanation == "PACK-Y: because"


# --------------------------------------------------------------------------------- engine


def test_engine_constructors_agree(pack: PolicyPackSpec) -> None:
    by_id = TenantPolicyEngine.for_pack("dairyco-brand", environ={})
    by_path = TenantPolicyEngine.from_yaml_path(PACKS_DIR / "dairyco-brand.yaml", environ={})
    reference = TenantPolicyEngine.reference(environ={})
    assert by_id.pack == by_path.pack == reference.pack == pack


def test_engine_exposes_the_contract_pack(engine: TenantPolicyEngine) -> None:
    assert flattened_to_ids(engine.to_contract_pack()) == BRAND_DAIRY


def test_engine_invariants_match_the_contract_names(engine: TenantPolicyEngine) -> None:
    assert set(engine.invariants()) == INVARIANT_IDS == set(PlatformInvariants.as_dict())
    assert all(engine.invariants().values())


def test_prompt_constraints_carry_the_bans_and_force_no_speech(engine: TenantPolicyEngine) -> None:
    constraints = engine.prompt_constraints()
    assert constraints.no_speech is True
    assert "non_kosher_food" in constraints.policy_bans
    assert "no_crushed" in constraints.policy_bans


def test_a_benign_override_reaches_the_pack(pack: PolicyPackSpec) -> None:
    engine = TenantPolicyEngine(pack, overrides={"allowed_tones": ["celebratory"]}, environ={})
    assert engine.pack.allowed_tones == ("celebratory",)


def test_an_override_with_a_bad_shape_is_refused(pack: PolicyPackSpec) -> None:
    with pytest.raises(PackAuthoringError):
        TenantPolicyEngine(pack, overrides={"allowed_tones": 5}, environ={})
