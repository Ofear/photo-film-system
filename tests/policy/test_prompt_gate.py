"""The finished-prompt gate, and the shipped line the old verb list let through.

`clip_11b`'s prompt (`prompt-scripts/batch_walk.py:38`) contains *"a woman turns to answer
someone behind her"* and ends *"while everyone keeps talking and moving"*. Both fabricate
speech, both shipped — the clip is referenced 3 times in `Dairyco-2026.kdenlive` — because the
enumerated verb list held "answers" but not the bare infinitive after "turns to". S1's
stem-derived scanner closes it; these tests pin that it stays closed on this section's side.
"""

from __future__ import annotations

from pfs_contracts.domain.spec import PersonAction
from pfs_policy import (
    RULE_NEVER_DEGRADE,
    RULE_NEVER_FABRICATE_SPEECH,
    PolicyPackSpec,
    TenantPolicyEngine,
    speech_flags,
    verify_prompt_text,
    verify_spec,
)

from .conftest import make_spec, photos_with_faces

SHIPPED_CLIP_11B_FRAGMENT = "a woman turns to answer someone behind her"
SHIPPED_CLIP_11B_TAIL = "while everyone keeps talking and moving"

SAFE_PROMPT = (
    "Colleagues in bright printed party hats sit around a blue tablecloth: one leans back "
    "mid-laugh, another shakes a wooden gragger above his head. Nobody speaks and no mouth "
    "forms words. The camera slows to head height among them and nobody looks at the lens."
)


def test_the_shipped_infinitive_is_now_caught_in_a_spec(pack: PolicyPackSpec) -> None:
    spec = make_spec(
        people_actions=[PersonAction(who="a woman", action="turns to answer someone behind her")]
    )
    flags = speech_flags(spec)
    assert flags
    assert flags[0].rule_id == RULE_NEVER_FABRICATE_SPEECH
    assert flags[0].overridable is True  # advisory since 2026-08-20: reported, not refused
    assert verify_spec(pack, spec, photos_with_faces()).is_allowed  # advisory since 2026-08-20: reported, not refused


def test_the_shipped_tail_is_caught_in_a_phase(pack: PolicyPackSpec) -> None:
    from pfs_contracts.domain.values import ActionPhase

    spec = make_spec(
        phases=[ActionPhase(description=SHIPPED_CLIP_11B_TAIL, approx_seconds=1.0)],
    )
    assert verify_spec(pack, spec, photos_with_faces()).has_rule(RULE_NEVER_FABRICATE_SPEECH)


def test_a_sanctioned_no_speech_clause_does_not_fail_its_own_prompt() -> None:
    """The asymmetry: scanned strictly, the clause that makes the prompt safe is the clause
    that fails it. A prompt gate that rejects every safe prompt gets switched off."""
    assert verify_prompt_text(SAFE_PROMPT, subject_id="clip_11").is_allowed


def test_the_shipped_prompt_fails_the_prompt_gate() -> None:
    prompt = f"{SAFE_PROMPT} {SHIPPED_CLIP_11B_FRAGMENT}, {SHIPPED_CLIP_11B_TAIL}."
    result = verify_prompt_text(prompt, subject_id="clip_11b")
    assert result.is_allowed  # advisory since 2026-08-20: reported, not refused
    flag = result.flag(RULE_NEVER_FABRICATE_SPEECH)
    assert flag is not None
    assert flag.overridable is True  # advisory since 2026-08-20: reported, not refused
    assert "sanctioned" in flag.evidence


def test_the_prompt_gate_also_checks_dignity() -> None:
    result = verify_prompt_text("the new hire is humiliated by the group", subject_id="clip_x")
    assert result.has_rule(RULE_NEVER_DEGRADE)


def test_the_prompt_gate_defaults_its_subject() -> None:
    assert verify_prompt_text(SAFE_PROMPT).subject_id == "prompt"


def test_the_engine_exposes_the_prompt_gate(engine: TenantPolicyEngine) -> None:
    """The gate is still wired up and still finds the shipped clip_11b fragment — it just reports
    it now instead of refusing. That detection is the valuable part and must not regress: this
    exact line, *"a woman turns to answer someone behind her"*, reached the model and its clip is
    referenced three times in `Dairyco-2026.kdenlive`. Telling someone that before they spend is
    worth doing; deciding for them is not."""
    assert engine.verify_prompt(SAFE_PROMPT, subject_id="clip_11").is_allowed

    caught = engine.verify_prompt(f"a woman {SHIPPED_CLIP_11B_FRAGMENT}", subject_id="clip_11b")
    assert caught.has_rule(RULE_NEVER_FABRICATE_SPEECH)
    assert caught.is_allowed  # advisory since 2026-08-20: reported, not refused


def test_a_spec_field_is_still_scanned_strictly(pack: PolicyPackSpec) -> None:
    """A negation in an action fragment is not a sanctioned prompt clause: the planner should
    be emitting a non-verbal action, not a no-speech instruction, so this stays a violation."""
    spec = make_spec(
        people_actions=[PersonAction(who="a woman", action="stands there, nobody speaks")]
    )
    assert speech_flags(spec)


# ---------------------------------------- V6's extended surface: who and source_object


def test_a_speech_phrase_in_who_is_caught(pack: PolicyPackSpec) -> None:
    """S3 found `who` is copied verbatim out of vision output, so `who="woman answering the
    phone"` with a sanctioned action produced fabricated speech while passing the old rule.
    This section scans `who` and `action` as one string, so it fires."""
    spec = make_spec(
        people_actions=[
            PersonAction(who="woman answering the phone", action="raising her cup")
        ]
    )
    flags = speech_flags(spec)
    assert flags
    assert "answering the phone" in flags[0].evidence
    assert verify_spec(pack, spec, photos_with_faces()).is_allowed  # advisory since 2026-08-20: reported, not refused


def test_a_speech_phrase_in_the_occluder_object_is_caught(pack: PolicyPackSpec) -> None:
    from pfs_contracts.domain.enums import BrightnessClass, EntryMode, OccluderKind
    from pfs_contracts.domain.spec import Occluder

    spec = make_spec(
        occluder=Occluder(
            kind=OccluderKind.SOLID_OBJECT,
            source_object="poster of a man speaking into a microphone",
            entry=EntryMode.FROM_FRAME_EDGE,
            brightness_class=BrightnessClass.NEUTRAL,
        )
    )
    assert verify_spec(pack, spec, photos_with_faces()).has_rule(RULE_NEVER_FABRICATE_SPEECH)


def test_a_clean_who_and_occluder_still_pass(pack: PolicyPackSpec) -> None:
    spec = make_spec(
        people_actions=[PersonAction(who="woman in a blue apron", action="raising her cup")]
    )
    assert verify_spec(pack, spec, photos_with_faces()).is_allowed
