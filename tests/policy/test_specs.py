"""Prompt-side gates on a `TransitionSpec`."""

from __future__ import annotations

import pytest

from pfs_contracts.domain.enums import CameraVerb, EntryMode, Severity
from pfs_contracts.domain.spec import PersonAction
from pfs_contracts.domain.values import ActionPhase, CameraMove, Prop
from pfs_policy import (
    RULE_EFFECT_BUDGET,
    RULE_NEVER_DEGRADE,
    RULE_NEVER_FABRICATE_FACE,
    RULE_NEVER_FABRICATE_SPEECH,
    PolicyDecision,
    PolicyPackSpec,
    effect_budget_flags,
    face_flags,
    spec_texts,
    speech_flags,
    verify_spec,
)

from .conftest import make_spec, photos_with_faces, photos_without_faces


def test_a_clean_spec_passes(pack: PolicyPackSpec) -> None:
    result = verify_spec(pack, make_spec(), photos_with_faces())
    assert result.decision is PolicyDecision.ALLOW
    assert result.flags == ()


def test_spec_texts_collects_every_authored_string() -> None:
    spec = make_spec(
        phases=[ActionPhase(description="the coat sweeps across the lens", approx_seconds=1.0)],
        props_entering=[Prop(description="a carton of milk", entry=EntryMode.FROM_FRAME_EDGE)],
        camera=[CameraMove(verb=CameraVerb.WHIP_PAN, note="motivated by an eyeline")],
        opening_claims=["colleagues already seated"],
    )
    texts = spec_texts(spec)
    assert "room tone, cups clinking" in texts
    assert "white visitor coat" in texts
    assert "a carton of milk" in texts
    assert "motivated by an eyeline" in texts
    assert "colleagues already seated" in texts
    assert any("coat sweeps" in t for t in texts)


@pytest.mark.parametrize(
    "action",
    [
        "calling out to her colleagues",
        "saying something to the group",
        "caught mid-sentence",
        "talking with a colleague",
    ],
)
def test_a_speech_verb_anywhere_is_reported(pack: PolicyPackSpec, action: str) -> None:
    spec = make_spec(people_actions=[PersonAction(who="woman in a blue apron", action=action)])
    result = verify_spec(pack, spec, photos_with_faces())
    assert result.decision is PolicyDecision.ALLOW  # advisory since 2026-08-20: reported, not refused
    flag = result.flag(RULE_NEVER_FABRICATE_SPEECH)
    assert flag is not None
    assert flag.overridable is True  # advisory since 2026-08-20: reported, not refused
    assert "eyeline" in flag.repair_hint


def test_a_speech_verb_in_the_soundscape_is_caught(pack: PolicyPackSpec) -> None:
    spec = make_spec(soundscape="room tone, someone shouting a toast")
    assert verify_spec(pack, spec, photos_with_faces()).has_rule(RULE_NEVER_FABRICATE_SPEECH)


def test_speech_flags_is_usable_alone() -> None:
    assert speech_flags(make_spec()) == ()


def test_a_face_shot_from_a_faceless_photo_is_reported(pack: PolicyPackSpec) -> None:
    spec = make_spec(
        people_actions=[PersonAction(who="the group", action="turning", covers_group=True)],
        phases=[ActionPhase(description="close up on his face as he grins", approx_seconds=1.0)],
    )
    result = verify_spec(pack, spec, photos_without_faces())
    flag = result.flag(RULE_NEVER_FABRICATE_FACE)
    assert flag is not None
    assert flag.overridable is True  # advisory since 2026-08-20: reported, not refused
    assert "none" in flag.evidence


def test_a_face_shot_from_a_visible_face_is_allowed(pack: PolicyPackSpec) -> None:
    spec = make_spec(
        phases=[ActionPhase(description="close up on his face as he grins", approx_seconds=1.0)]
    )
    assert not verify_spec(pack, spec, photos_with_faces()).has_rule(RULE_NEVER_FABRICATE_FACE)


def test_the_face_gate_fails_closed_without_photo_facts(pack: PolicyPackSpec) -> None:
    """Unverifiable is not the same as fine."""
    result = verify_spec(pack, make_spec(), None)
    flag = result.flag(RULE_NEVER_FABRICATE_FACE)
    assert flag is not None
    assert "cannot verify" in flag.reason


def test_a_group_only_spec_with_no_face_cue_needs_no_face_facts(pack: PolicyPackSpec) -> None:
    spec = make_spec(
        people_actions=[
            PersonAction(who="everyone at the table", action="shoulders shifting", covers_group=True)
        ],
        soundscape="room tone",
    )
    assert face_flags(spec, None) == ()


def test_degrading_content_is_reported_and_overridable(pack: PolicyPackSpec) -> None:
    spec = make_spec(
        people_actions=[PersonAction(who="man in grey t-shirt", action="being mocked by the group")]
    )
    result = verify_spec(pack, spec, photos_with_faces())
    flag = result.flag(RULE_NEVER_DEGRADE)
    assert flag is not None
    assert flag.overridable is True  # advisory since 2026-08-20: reported, not refused


def test_a_content_ban_fires_on_a_prop_description(pack: PolicyPackSpec) -> None:
    spec = make_spec(
        props_entering=[
            Prop(description="a tray of shrimp skewers", entry=EntryMode.FROM_FRAME_EDGE)
        ]
    )
    result = verify_spec(pack, spec, photos_with_faces())
    assert result.has_rule("PACK-CONTENT-BAN:non_kosher_food")
    assert not result.is_allowed  # a ban the TENANT chose still stops


def test_product_mishandling_is_blocked(pack: PolicyPackSpec) -> None:
    spec = make_spec(
        people_actions=[
            PersonAction(who="man in grey t-shirt", action="slamming the yogurt cup on the table")
        ]
    )
    result = verify_spec(pack, spec, photos_with_faces())
    flag = result.flag("PACK-PRODUCT-HANDLING:slammed")
    assert flag is not None
    assert "poured" in flag.reason
    assert "raised" in flag.repair_hint


def test_a_required_handling_verb_passes(pack: PolicyPackSpec) -> None:
    spec = make_spec(
        people_actions=[
            PersonAction(who="man in grey t-shirt", action="pouring milk into a glass")
        ]
    )
    assert verify_spec(pack, spec, photos_with_faces()).is_allowed


def test_effect_budget_is_degrading_not_blocking(pack: PolicyPackSpec) -> None:
    """A pack rule with a softer severity: the reference film shipped two clips that broke
    a soft rule because every alternative broke a harder one."""
    spec = make_spec(effect_budget_s=2.5)
    result = verify_spec(pack, spec, photos_with_faces())
    flag = result.flag(RULE_EFFECT_BUDGET)
    assert flag is not None
    assert flag.severity is Severity.DEGRADING
    assert result.is_allowed  # degrading never blocks
    assert effect_budget_flags(pack, make_spec()) == ()


def test_a_gate_b_override_clears_a_pack_rule(pack: PolicyPackSpec) -> None:
    spec = make_spec(
        props_entering=[Prop(description="a glass of wine", entry=EntryMode.FROM_FRAME_EDGE)],
        overrides={"PACK-CONTENT-BAN:alcohol": "kiddush wine, approved by brand"},
    )
    result = verify_spec(pack, spec, photos_with_faces())
    flag = result.flag("PACK-CONTENT-BAN:alcohol")
    assert flag is not None
    assert flag.overridden_by == "gate_b"
    assert result.is_allowed


def test_violations_convert_to_the_shared_contract_shape(pack: PolicyPackSpec) -> None:
    spec = make_spec(
        people_actions=[PersonAction(who="woman in a blue apron", action="saying hello")]
    )
    violation = verify_spec(pack, spec, photos_with_faces()).flags[0].to_violation()
    assert violation.rule_id == RULE_NEVER_FABRICATE_SPEECH
    assert violation.severity is Severity.DEGRADING  # advisory since 2026-08-20: reported, not refused
    assert violation.overridden is False
    assert violation.suggested_repair
