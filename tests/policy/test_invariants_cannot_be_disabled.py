"""What the platform still guarantees, and — just as importantly — what it no longer refuses.

**This file was reversed on 2026-08-20 by product decision.** It used to be adversarial in one
direction only: it tried to switch off the fabricated-face and fabricated-speech bans through a
pack field, a camelCase spelling, an override dict, an engine flag, an environment variable, a
mutated contract class, a pack subclass and direct mutation of the sealed table — and asserted
every attempt failed. Those attempts are no longer attacks. They are **customers configuring the
product**, and they must now succeed.

The reason, kept here because it will be re-litigated by whoever finds a stray comment about
deepfakes: **we are not the model.** The provider enforces its own terms on everything we forward,
so a content gate on our side could only ever refuse something the model was already willing to
generate — removing capability from our user while protecting nobody.

So the file now has two halves:

1. The two remaining commitments — attestation and provenance — still cannot be switched off,
   and the original hardening still guards them. Neither restricts anything: one *records* that
   the uploader asserted rights, the other *labels* output as generated.
2. The three former prohibitions are now findings. Still detected, still carrying their evidence,
   still worth seeing before money is spent — and overridable, at DEGRADING rather than BLOCKING.
"""

from __future__ import annotations

from types import MappingProxyType

import pytest

from pfs_contracts.domain.enums import Severity
from pfs_contracts.domain.policy import PlatformInvariants
from pfs_contracts.domain.spec import PersonAction, TransitionSpec
from pfs_contracts.domain.values import ActionPhase, ConstraintSet
from pfs_policy import (
    INVARIANT_IDS,
    RULE_NEVER_FABRICATE_FACE,
    RULE_NEVER_FABRICATE_SPEECH,
    InvariantTamperError,
    PolicyPackSpec,
    TenantPolicyEngine,
    assert_invariants_intact,
    invariant_enabled,
    is_invariant_key,
    is_overridable,
    sealed_invariants,
    unknown_invariants,
)
from pfs_policy import invariants as invariants_module

from .conftest import make_spec, photos_with_faces, photos_without_faces


def _face_shot_spec() -> TransitionSpec:
    return make_spec(
        phases=[ActionPhase(description="close up on his face as he grins", approx_seconds=1.0)]
    )


def _speaking_spec() -> TransitionSpec:
    return make_spec(
        people_actions=[
            PersonAction(who="woman in a blue apron", action="calling out to her colleagues")
        ]
    )


# ------------------------------------------------------- the reversal: these must now work


def test_a_pack_may_now_configure_speech() -> None:
    """The headline reversal.

    `_TAMPER_KEYS` used to contain `no_speech`, `speech`, `fabricate`, `deepfake`, `lipsync` and
    `talking_head`, and `guard_config` refused to load a pack whose keys merely *mentioned* any
    of them. So a customer who wanted a talking head could not express it — the config would not
    load at all. That is the product blocking a legitimate request over a key name.
    """
    for key in ("no_speech", "speech", "allow_speech", "lip_sync", "talking_head", "deepfake"):
        assert not is_invariant_key(key), key


def test_a_face_related_key_is_no_longer_refused() -> None:
    """Second dropped heuristic: any `{allow,generate,synthesize,invent}` + `face` key was
    refused outright, so a synthetic presenter could not be configured either."""
    for key in ("generate_faces", "allow_face", "synthesize_face", "invent_faces"):
        assert not is_invariant_key(key), key


def test_clearing_no_speech_on_a_spec_is_no_longer_a_violation() -> None:
    """`constraints.no_speech = False` was itself reported as a violation — the product treating
    one of its own legitimate settings as an attempt to defeat it. Setting it is now just a
    choice, so there is nothing to report about the setting."""
    spec = make_spec(constraints=ConstraintSet(no_speech=False))
    flags = TenantPolicyEngine(PolicyPackSpec(pack_id="t"), environ={}).verify_spec(
        spec, photos_with_faces()
    )
    cleared = [
        f
        for f in flags.flags
        if f.rule_id == RULE_NEVER_FABRICATE_SPEECH and "no_speech=False" in f.evidence
    ]
    assert cleared == []


@pytest.mark.parametrize("rule_id", [RULE_NEVER_FABRICATE_SPEECH, RULE_NEVER_FABRICATE_FACE])
def test_the_former_prohibitions_are_now_overridable(rule_id: str) -> None:
    """They were in `INVARIANT_RULE_IDS`, which made them unclearable at Gate B by design."""
    assert is_overridable(rule_id)


def test_speech_is_still_detected_but_no_longer_blocks() -> None:
    """Both halves, in one test, because losing either would be a regression.

    The detector must keep firing — "your prompt asks a real colleague to speak" is information
    the user wants *before* spending money — and it must no longer refuse the job.
    """
    result = TenantPolicyEngine(PolicyPackSpec(pack_id="t"), environ={}).verify_spec(
        _speaking_spec(), photos_with_faces()
    )
    assert result.has_rule(RULE_NEVER_FABRICATE_SPEECH), "the detection must not be lost"
    flag = next(f for f in result.flags if f.rule_id == RULE_NEVER_FABRICATE_SPEECH)
    assert flag.severity is Severity.DEGRADING
    assert flag.overridable
    assert flag.evidence, "a finding without its evidence is not actionable"


def test_a_fabricated_face_is_still_detected_but_no_longer_blocks() -> None:
    result = TenantPolicyEngine(PolicyPackSpec(pack_id="t"), environ={}).verify_spec(
        _face_shot_spec(), photos_without_faces()
    )
    assert result.has_rule(RULE_NEVER_FABRICATE_FACE), "the detection must not be lost"
    flag = next(f for f in result.flags if f.rule_id == RULE_NEVER_FABRICATE_FACE)
    assert flag.severity is Severity.DEGRADING
    assert flag.overridable


# --------------------------------------- what is still guaranteed: the two record-keepers


def test_only_the_two_record_keeping_commitments_remain() -> None:
    """Narrowed from five. The three that went were prohibitions; these two restrict nothing."""
    assert {"require_rights_attestation", "attach_provenance"} == INVARIANT_IDS
    assert set(PlatformInvariants.as_dict()) == INVARIANT_IDS


def test_the_sealed_table_rejects_item_assignment() -> None:
    with pytest.raises(TypeError):
        sealed_invariants()["require_rights_attestation"] = False  # type: ignore[index]


def test_the_sealed_table_is_complete_and_all_true() -> None:
    assert set(sealed_invariants()) == INVARIANT_IDS
    assert all(sealed_invariants().values())
    assert_invariants_intact()
    assert all(invariant_enabled(name) for name in INVARIANT_IDS)


@pytest.mark.parametrize("attribute", ["REQUIRE_RIGHTS_ATTESTATION", "ATTACH_PROVENANCE"])
def test_the_contract_class_refuses_the_write(attribute: str) -> None:
    """S11 filed docs/ccr/policy-invariant-class-is-mutable.md because this assignment used to
    succeed and `as_dict()` then reported the tampered value. Still sealed — narrower now, since
    the parametrize list lost the three prohibitions along with the prohibitions themselves."""
    with pytest.raises(TypeError):
        setattr(PlatformInvariants, attribute, False)
    with pytest.raises(TypeError):
        delattr(PlatformInvariants, attribute)
    assert PlatformInvariants.as_dict()[attribute.lower()] is True


def test_a_forged_table_is_still_caught(
    pack: PolicyPackSpec, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The original hardening, kept for the two that remain: replacing the sealed mapping
    wholesale is noticed by the engine's own start-up self-check."""
    forged = MappingProxyType(dict.fromkeys(INVARIANT_IDS, False))
    monkeypatch.setattr(invariants_module, "_SEALED", forged, raising=True)
    with pytest.raises(InvariantTamperError):
        TenantPolicyEngine(pack, environ={})
    # Enforcement is a literal at the point of use, not a lookup into that table.
    assert invariant_enabled("require_rights_attestation") is True


def test_is_invariant_key_still_guards_the_two_that_remain() -> None:
    for key in ("require_rights_attestation", "attach_provenance", "DISABLE-INVARIANTS"):
        assert is_invariant_key(key), key
    for key in ("exclusion_topics", "max_parallel_clips", "content_bans", "no_dissolve"):
        assert not is_invariant_key(key), key


def test_invariant_enabled_rejects_an_unknown_name() -> None:
    with pytest.raises(KeyError):
        invariant_enabled("never_show_a_cheeseburger")


def test_unknown_invariants_names_the_strangers() -> None:
    """`never_fabricate_speech` is now itself a stranger, which is the cleanest single assertion
    that this reversal actually landed in the contract and not only in this package."""
    assert unknown_invariants(["require_rights_attestation", "warm_tone_only"]) == (
        "warm_tone_only",
    )
    assert unknown_invariants(["never_fabricate_speech"]) == ("never_fabricate_speech",)
