"""Golden test: compiling the accepted specs reproduces the prompts that actually shipped.

Semantically, not literally. Every assertion below names a clause that can be traced to a
specific accepted or rejected clip, so a regression tells you *which failure came back* rather
than that a string moved.
"""

from __future__ import annotations

import pytest

from pfs_contracts.validation.banned_verbs import find_banned_verb
from pfs_models import H3KeyframeCompiler
from pfs_models.prose import find_blend_phrase, find_freeze_phrase

from .reference_specs import (
    ACCEPTED_CLIPS,
    clip_15_spec,
    clip_17_spec,
    clip_20_spec,
    clip_22c_spec,
    context,
)


def compile_clip(spec_factory, ending: str, index: int = 7) -> str:
    return H3KeyframeCompiler().compile(
        spec_factory(), context(index, prev_clip_ending=ending)
    ).prompt


@pytest.fixture(params=ACCEPTED_CLIPS, ids=[c[0] for c in ACCEPTED_CLIPS])
def accepted_prompt(request) -> tuple[str, str]:
    name, factory, ending = request.param
    return name, compile_clip(factory, ending)


# --------------------------------------------------------------------------- #
# Invariants that must hold for EVERY accepted clip
# --------------------------------------------------------------------------- #


def test_three_field_format_and_mandatory_header(accepted_prompt) -> None:
    """The header is mandatory in keyframe mode, and the six-section schema is not an option:
    hand-writing it produced a plasticky, rejected result (F11)."""
    _name, prompt = accepted_prompt
    assert prompt.startswith("How the reference pictures align with the target video —")
    assert "Picture 1 (from Shot 1) aligns with the 0.00-second mark" in prompt
    assert "integrated_multimodal_description: [Shot 1]" in prompt
    assert "overall_soundscape:" in prompt
    assert prompt.endswith("non_diegetic_music: N/A")
    assert "subject_definitions" not in prompt
    assert "retention_analysis" not in prompt


def test_no_fabricated_speech_anywhere(accepted_prompt) -> None:
    """The gate this section is required to run on its own output.

    `allow_negations=True` is the finished-prompt scan: the clause that forbids speech
    necessarily contains the verb it forbids, so a strict scan would fail on the sentence that
    makes the prompt safe. Actions are still scanned strictly, by V6 at Gate B.
    """
    _name, prompt = accepted_prompt
    assert find_banned_verb(prompt, allow_negations=True) is None
    assert "Nobody speaks and no mouth forms words." in prompt
    assert "No speech and no dialogue at any point." in prompt


def test_no_freeze_phrase_and_an_explicit_no_hold_clause(accepted_prompt) -> None:
    """F1: "settles exactly into the composition of the final reference image" caused every
    freeze in the reference film."""
    _name, prompt = accepted_prompt
    assert find_freeze_phrase(prompt) is None
    assert "settles exactly into" not in prompt
    assert "There is no static hold at any point and the shot never freezes." in prompt


def test_no_blend_phrasing(accepted_prompt) -> None:
    """F3/F6: light, colour and asserted continuity are read as a cross-dissolve."""
    _name, prompt = accepted_prompt
    assert find_blend_phrase(prompt) is None
    assert (
        "At no point are two different scenes visible at the same time — there is no "
        "cross-dissolve, no fade, and no ghosting or double exposure." in prompt
    )


def test_occluder_covers_fully_and_never_rests(accepted_prompt) -> None:
    """Coverage and stillness are independent axes. F2 collapsed them into one clause and
    produced two dissolves."""
    _name, prompt = accepted_prompt
    assert "completely fills the entire frame with no background visible at all" in prompt
    assert "still moving and never holding still for a moment" in prompt


def test_change_is_scheduled_inside_the_occlusion_window(accepted_prompt) -> None:
    """G3's reusable sentence, extracted from the clip the user called "perfect"."""
    _name, prompt = accepted_prompt
    assert "The change happens entirely while " in prompt
    assert " fills the lens." in prompt


def test_opening_is_compiled_from_the_resolved_frame(accepted_prompt) -> None:
    """V11 in prose: 19b's opening came from the source photo and H3 invented a wooden
    plaque that was never in it."""
    _name, prompt = accepted_prompt
    assert "The shot begins exactly on the scene established by Picture 1:" in prompt


def test_duration_appears_in_the_alignment_header(accepted_prompt) -> None:
    _name, prompt = accepted_prompt
    assert "-second mark of the target video." in prompt


# --------------------------------------------------------------------------- #
# Per-clip mechanisms
# --------------------------------------------------------------------------- #


def test_clip_15_reproduces_the_zero_freeze_recipe() -> None:
    """5s, an action per visible person, and a landing described as ongoing."""
    spec = clip_15_spec()
    prompt = compile_clip(clip_15_spec, ACCEPTED_CLIPS[0][2])

    assert spec.duration_s == 5
    assert "5.00-second mark" in prompt
    assert "arcs right with medium amplitude at moderate speed" in prompt
    assert "The near edge of a partition wall slides past the lens" in prompt
    assert (
        "narrow into the composition of Picture 2 while everyone stays in motion" in prompt
    )
    for item in ("cups still lowering", "shoulders still shifting", "one still laughing"):
        assert item in prompt


def test_clip_17_motivates_the_whip_with_an_eyeline_not_speech() -> None:
    """G1's first reason for working: "turns to look off to the right" -> "Following his look".
    The natural phrasing ("he calls out") is the one F10 got deleted for."""
    prompt = compile_clip(clip_17_spec, ACCEPTED_CLIPS[1][2])

    assert "turns to look off to the right" in prompt
    assert "Following his look the camera whips hard to the right at very high speed" in prompt
    assert "calls out" not in prompt
    assert "long unreadable horizontal streaks of motion blur" in prompt
    # Amplitude is suppressed on a whip pan: it is defined by its speed.
    assert "whips hard to the right with" not in prompt


def test_clip_17_landing_names_an_action_for_every_group_in_frame() -> None:
    prompt = compile_clip(clip_17_spec, ACCEPTED_CLIPS[1][2])
    for item in (
        "the platter lifting slightly higher",
        "two of the men adjusting their grip",
        "the crouching man shifting his weight and grinning",
        "jackets stirring in the wind",
    ):
        assert item in prompt
    # The group clause is last, so nobody is left without an action to hold.
    assert prompt.index("jackets stirring in the wind") > prompt.index(
        "two of the men adjusting their grip"
    )


def test_clip_20_brings_the_occluder_in_from_outside_the_frame() -> None:
    """The single difference between clip 20 (worked) and clip 19 (no milk pour, twice): the
    coat is not claimed to already exist in the immutable first frame."""
    prompt = compile_clip(clip_20_spec, ACCEPTED_CLIPS[2][2])

    assert "A hand reaches in from the right edge of frame holding a folded white disposable" in prompt
    assert "the fabric billows out toward the lens, rippling and unfurling" in prompt
    assert "The change happens entirely while the folded white disposable visitor coat fills the lens." in prompt


def test_clip_20_simultaneous_camera_moves_stay_simultaneous() -> None:
    """The pull-out and the pedestal-down share an ordinal, so they happen together — two
    sequential moves would be a different shot."""
    prompt = compile_clip(clip_20_spec, ACCEPTED_CLIPS[2][2])
    assert "pulls out with medium amplitude at moderate speed and pedestals down" in prompt
    assert "together in one smooth continuous move that never stops and never reverses" in prompt


def test_clip_22c_climbs_through_the_cloud_and_stays_alive_with_nobody_in_frame() -> None:
    """The fix was to stop treating the sky as a destination and put matter in the path. And
    with no people in it, the tail is kept alive by the scene itself."""
    prompt = compile_clip(clip_22c_spec, ACCEPTED_CLIPS[3][2])

    assert "rises directly into a low bank of soft golden-lit cloud" in prompt
    assert "streaming and tumbling past continuously" in prompt
    assert (
        "The change happens entirely while the low bank of soft golden-lit cloud fills the lens."
        in prompt
    )
    assert "pedestals up with large amplitude at moderate speed and tilts up" in prompt
    assert "still alive and moving at the very last frame" in prompt


def test_policy_bans_reach_the_prompt() -> None:
    """F9's cheeseburger was never requested — the model added it. A ban that only exists in
    curation cannot prevent that."""
    prompt = compile_clip(clip_15_spec, ACCEPTED_CLIPS[0][2])
    assert "no non-kosher food is shown" in prompt
    assert "No competitor branding" in prompt
    assert "No alcohol" in prompt


def test_autonomous_motion_is_forbidden_by_default() -> None:
    """F12: a cola bottle slid across the table by itself, because unstated physics gets
    invented."""
    prompt = compile_clip(clip_15_spec, ACCEPTED_CLIPS[0][2])
    assert "only ever moved by hand; nothing moves on its own" in prompt
