"""`H3ScriptCompiler`: a written scene becomes a prompt, and the gates still decide.

The compiler asks a language model to work out the shot, which means the prompt is no longer
assembled from a vocabulary this repo controls. So the thing worth testing hardest is not that
a good answer produces a good prompt — it is that a BAD answer never reaches a paid endpoint.
"""

from __future__ import annotations

from typing import Any

import pytest

from pfs_contracts.domain.enums import ClipRole, DeviceFamily, GenMode
from pfs_contracts.domain.policy import PolicyPack
from pfs_contracts.domain.spec import ClipContext, TransitionSpec
from pfs_contracts.domain.values import ConstraintSet
from pfs_models import H3ScriptCompiler, prose
from pfs_models.compilers.h3_script import SCENE_SCHEMA

GOOD = {
    "shot": (
        "A woman at a desk turns to look at a binder held out to her from the left, then takes "
        "it in both hands as paper folders build up around her."
    ),
    "camera": "The camera pulls back slowly and without pause.",
    "sound": "quiet office room tone with keyboards further off",
}


class ScriptedLLM:
    """Returns each canned answer in turn, so a first bad answer can be followed by a good one."""

    id = "test-llm"

    def __init__(self, *answers: dict[str, Any]) -> None:
        self.answers = list(answers)
        self.prompts: list[str] = []

    def complete(
        self, prompt: str, schema: dict[str, Any], *, temperature: float = 0.2
    ) -> dict[str, Any]:
        self.prompts.append(prompt)
        return self.answers[min(len(self.prompts) - 1, len(self.answers) - 1)]


def spec(**kw: object) -> TransitionSpec:
    fields: dict[str, object] = {
        "from_photo": "scene-2",
        "to_photo": "scene-2",
        "role": ClipRole.BODY,
        "duration_s": 4,
        "device_family": DeviceFamily.TEMPORAL,
        "occluder": None,
        "scene_text": 'The manager hands her a seventh protocol. Manager: "Now seven."',
        "reference_asset_ids": ("ref-2",),
    }
    fields.update(kw)
    return TransitionSpec(**fields)  # type: ignore[arg-type]


def ctx(index: int = 2, total: int = 6) -> ClipContext:
    return ClipContext(
        position_in_film=(index, total), chains_from_previous=False, policy=PolicyPack()
    )


# --------------------------------------------------------------------------- #
# The gate, which is the whole guarantee
# --------------------------------------------------------------------------- #


def test_a_model_that_writes_the_dialogue_is_caught_and_told_why() -> None:
    """The case from the real brief. Scene 2 contains dialogue, and a model handed dialogue
    writes dialogue. `prose.self_check` catches the speech verb, and the retry quotes the
    violation back — a model usually fixes a named mistake when told."""
    llm = ScriptedLLM(
        {**GOOD, "shot": "The manager approaches and asks her how many studies she is managing."},
        GOOD,
    )
    payload = H3ScriptCompiler(llm=llm).compile(spec(), ctx())

    assert len(llm.prompts) == 2, "the first answer should have been rejected"
    assert "REJECTED by an automatic check" in llm.prompts[1]
    assert "banned speech verb" in llm.prompts[1]
    assert "asks" not in payload.prompt


def test_a_model_that_keeps_breaking_a_gate_spends_nothing() -> None:
    """The retry is a convenience; the gate is the guarantee. Two bad answers must produce no
    payload at all, because the next thing after a compile is a paid call."""
    bad = {**GOOD, "shot": "The light brightens into the next room."}
    llm = ScriptedLLM(bad, bad)
    with pytest.raises(prose.ProseViolation, match="still trips a prose gate after 2 attempts"):
        H3ScriptCompiler(llm=llm).compile(spec(), ctx())
    assert len(llm.prompts) == 2


@pytest.mark.parametrize(
    ("field", "text"),
    [
        ("shot", "She settles exactly into the composition of the final frame."),
        ("shot", "The room dissolves into a bright corridor."),
        ("camera", "The camera cross-fades to a wide."),
    ],
)
def test_every_gate_runs_on_what_the_model_wrote(field: str, text: str) -> None:
    """A freeze phrase, a blend phrase and a blend phrase in the camera field. The model is told
    all three rules; it is not trusted with any of them."""
    llm = ScriptedLLM({**GOOD, field: text})
    with pytest.raises(prose.ProseViolation):
        H3ScriptCompiler(llm=llm, max_attempts=1).compile(spec(), ctx())


# --------------------------------------------------------------------------- #
# What the model is told
# --------------------------------------------------------------------------- #


def test_the_scene_reaches_the_model_verbatim() -> None:
    """The author's words are the input. Paraphrasing them in the planner or here would lose
    whatever they meant that our vocabulary has no word for."""
    llm = ScriptedLLM(GOOD)
    H3ScriptCompiler(llm=llm).compile(spec(), ctx())
    assert 'Manager: "Now seven."' in llm.prompts[0]
    assert "THE SCENE, in the author's own words" in llm.prompts[0]


def test_the_model_is_told_the_references_are_look_not_storyboard() -> None:
    """A reference image is not a keyframe. Reference mode does not pin any frame, so a model
    told to reproduce the image exactly is being set an impossible task.

    Now said in the vendor's own vocabulary rather than ours. `<Subject N>` is reusable visible
    content; `<Picture N>` is *"a reference image used as a concrete target frame or
    shot-planning anchor"*. A look reference is the former, and the guide is explicit that
    *"if an image is used only to define a character, scene, costume, or style, do not create a
    standalone picture entry"*. Sending "Image 1" said neither, and the model resolved the
    ambiguity as ANCHOR -- the reviewer's poster panels came back with their layout copied.
    """
    llm = ScriptedLLM(GOOD)
    payload = H3ScriptCompiler(llm=llm).compile(spec(reference_asset_ids=("a", "b")), ctx())
    assert "<Subject 1> is the PLACE" in llm.prompts[0]
    assert "never its layout" in llm.prompts[0]
    # In the payload, the LAYOUT is what gets dropped -- and only the layout. An earlier
    # version marked the whole reference `weak_reference` ("only broad similarity in style,
    # category, composition, or atmosphere is retained") to say "not a layout", and the model
    # duly dropped the wardrobe and the clinical setting with it, returning a generic grey
    # office. The owner caught that on a real take. Wardrobe and setting are now their own
    # subjects and both are `fully_preserved`.
    assert "weak_reference" not in payload.prompt
    assert "fully_preserved" in payload.prompt
    assert "is never reproduced" in payload.prompt
    assert "not a generic corporate one" in payload.prompt


def test_a_scene_with_no_reference_is_told_the_words_carry_the_look() -> None:
    llm = ScriptedLLM(GOOD)
    H3ScriptCompiler(llm=llm).compile(spec(reference_asset_ids=(), scene_text="A dark room."), ctx())
    assert "No reference image is supplied" in llm.prompts[0]


def test_the_dialogue_rule_names_the_eyeline_replacement() -> None:
    """A prohibition alone does not help. Measured on this film: adding "never cuts" to a prompt
    that cut made it WORSE, 11.6x became 14.5x. The rule has to say what to do instead."""
    llm = ScriptedLLM(GOOD)
    H3ScriptCompiler(llm=llm).compile(spec(), ctx())
    assert "EYELINE" in llm.prompts[0]
    assert "The meaning survives; the speech does not." in llm.prompts[0]


# --------------------------------------------------------------------------- #
# The payload
# --------------------------------------------------------------------------- #


def test_the_payload_is_reference_mode_and_carries_no_alignment_header() -> None:
    """Reference mode has no Picture 2, so the vendor's alignment header would promise a frame
    that does not exist."""
    payload = H3ScriptCompiler(llm=ScriptedLLM(GOOD)).compile(spec(), ctx())
    assert payload.mode is GenMode.REFERENCE
    assert "align" not in payload.prompt.lower()
    assert payload.body["duration"] == 4
    assert payload.prompt_sha256


def test_no_clause_is_written_twice() -> None:
    """`prose.constraint_clauses` already emits no-freeze, no-dissolve and no-text from the
    ConstraintSet. Adding any of them again here duplicated the sentence in the prompt, which is
    how the first version of this compiler read."""
    payload = H3ScriptCompiler(llm=ScriptedLLM(GOOD)).compile(spec(), ctx())
    for clause in (prose.NO_FREEZE, prose.NO_TEXT, prose.NO_SPEECH, prose.NO_DISSOLVE):
        assert payload.prompt.count(clause) == 1, clause


def test_an_end_card_keeps_its_frozen_tail() -> None:
    """The one place a frozen tail is CORRECT (`AC-G-05`). Both halves must agree: the clause is
    suppressed AND the model is told it may come to rest, or it gets a contradiction."""
    llm = ScriptedLLM(GOOD)
    payload = H3ScriptCompiler(llm=llm).compile(spec(role=ClipRole.END_CARD), ctx())
    assert prose.NO_FREEZE not in payload.prompt
    assert "no_freeze" not in payload.asserted_clauses
    assert "END CARD" in llm.prompts[0]


def test_asserted_clauses_follow_the_constraints_rather_than_a_fixed_list() -> None:
    """QC joins an outcome back to the words that caused it, so a hardcoded list would drift
    from the prompt the moment a constraint was turned off."""
    payload = H3ScriptCompiler(llm=ScriptedLLM(GOOD)).compile(
        spec(constraints=ConstraintSet(no_dissolve=False, no_text=False)), ctx()
    )
    assert "no_dissolve" not in payload.asserted_clauses
    assert "text_integrity" not in payload.asserted_clauses
    assert "no_freeze" in payload.asserted_clauses
    assert "no_speech" in payload.asserted_clauses


def test_a_photo_transition_is_refused_rather_than_compiled_badly() -> None:
    """This compiler has no occluder vocabulary, on purpose. Silently accepting a photo-to-photo
    spec would send a transition out with no mechanism at all."""
    unscripted = TransitionSpec(
        from_photo="p1", to_photo="p2", role=ClipRole.BODY, duration_s=4,
        device_family=DeviceFamily.OBJECT_OCCLUSION, occluder=None,
    )
    with pytest.raises(prose.ProseViolation, match="needs a scripted spec"):
        H3ScriptCompiler(llm=ScriptedLLM(GOOD)).compile(unscripted, ctx())


def test_a_text_bearing_scene_is_forced_to_2k() -> None:
    """Hebrew garbles at 768P and renders correctly at 2K."""
    payload = H3ScriptCompiler(llm=ScriptedLLM(GOOD), resolution="768P").compile(
        spec(constraints=ConstraintSet(no_text=False)), ctx()
    )
    assert payload.resolution == "2K"


# --------------------------------------------------------------------------- #
# Identity and continuity: The reviewer's first and last notes
# --------------------------------------------------------------------------- #


def test_the_identity_lock_reaches_the_VIDEO_model_not_only_the_writer() -> None:
    """The bug this pins is subtle and was real for one commit.

    The writer LLM and the video model are DIFFERENT models reading DIFFERENT text. Telling the
    writer "keep the same face" only shapes its prose, and shaped prose is not an instruction.
    H3 sees the assembled prompt and nothing else, so the lock has to be in there.
    """
    llm = ScriptedLLM(GOOD)
    payload = H3ScriptCompiler(llm=llm).compile(
        spec(identity_asset_ids=("face",), reference_asset_ids=("face", "panel-2")), ctx()
    )
    assert "<Subject 1>" in payload.prompt
    assert "do not alter or invent a different face" in payload.prompt
    assert "identity_locked" in payload.asserted_clauses
    # The label must also be DEFINED in the prompt, or the lock points at nothing. The guide:
    # "Keep reference labels consistent ... across every section".
    assert "subject_definitions:" in payload.prompt
    assert "<Subject 1> is the one person this film follows" in payload.prompt
    assert "fully_preserved" in payload.prompt
    # And the writer is told too, because a shot description that fights the lock is worse
    # than one that agrees with it.
    assert "<Subject 1> is the one person this film follows" in llm.prompts[0]


def test_the_identity_clause_names_only_the_identity_images() -> None:
    """Identity images LEAD the reference list by contract, and the two SUBJECTS must not blur.

    A lock that reached the look references as well would pin the character to an office photo.
    So `<Subject 1>` cites only the identity pictures and `<Subject 2>` cites only the rest --
    and the pictures are partitioned, never shared.
    """
    payload = H3ScriptCompiler(llm=ScriptedLLM(GOOD)).compile(
        spec(identity_asset_ids=("face",), reference_asset_ids=("face", "office", "panel")), ctx()
    )
    identity_line = next(
        line for line in payload.prompt.splitlines() if line.startswith("<Subject 1> is the one")
    )
    look_line = next(
        line for line in payload.prompt.splitlines() if line.startswith("<Subject 3> is the PLACE")
    )
    assert "<Picture 1>" in identity_line
    assert "<Picture 2>" not in identity_line and "<Picture 3>" not in identity_line
    assert "<Picture 2>" in look_line and "<Picture 3>" in look_line
    assert "<Picture 1>" not in look_line
    # The face lock names the subject, never the look subject.
    assert "as <Subject 1> —" in payload.prompt or "as <Subject 1> -" in payload.prompt


def test_two_identity_images_are_both_named() -> None:
    """Two faces are ONE subject shown by two pictures, which is the guide's own shape:
    "One subject may be defined by multiple reference assets"."""
    payload = H3ScriptCompiler(llm=ScriptedLLM(GOOD)).compile(
        spec(identity_asset_ids=("face", "body"), reference_asset_ids=("face", "body", "panel")),
        ctx(),
    )
    identity_line = next(
        line for line in payload.prompt.splitlines() if line.startswith("<Subject 1> is the one")
    )
    assert "<Picture 1>" in identity_line and "<Picture 2>" in identity_line
    assert "<Picture 3>" not in identity_line


def test_a_scene_with_no_identity_reference_gets_no_lock() -> None:
    """An empty lock would tell the model to match a face it was never given."""
    payload = H3ScriptCompiler(llm=ScriptedLLM(GOOD)).compile(spec(), ctx())
    assert "invent a different face" not in payload.prompt
    assert "identity_locked" not in payload.asserted_clauses


def test_a_continuing_scene_names_what_must_stay_the_same() -> None:
    """Reference mode cannot pin a frame, so continuity has to be NAMED — and named on the
    dimensions that actually break between independently generated shots."""
    llm = ScriptedLLM(GOOD)
    payload = H3ScriptCompiler(llm=llm).compile(spec(continues_previous=True), ctx())
    assert "continues the shot immediately before it" in payload.prompt
    assert "the same room, the same desk" in payload.prompt
    assert "continues_previous" in payload.asserted_clauses
    assert "continues the shot immediately before it" in llm.prompts[0]


def test_a_standalone_scene_gets_no_continuity_clause() -> None:
    payload = H3ScriptCompiler(llm=ScriptedLLM(GOOD)).compile(spec(), ctx())
    assert "continues the shot immediately before it" not in payload.prompt
    assert "continues_previous" not in payload.asserted_clauses


def test_the_rules_forbid_asking_for_stillness_and_say_what_to_do_instead() -> None:
    """Craft rule 9, and it was paid for twice in one run.

    The reviewer's note on scene 3 was that the head movement was exaggerated. The brief was rewritten
    to say she "stays almost still" — and QC rejected the take with a **2.62s frozen tail on a
    7.29s clip**, 36% frozen, while scene 1 came back with a median frame-to-frame motion of
    **0.51** against a normal 4.36. "Still" reads to the model as idle time.

    A prohibition alone would not have helped, which is the lesson this whole film keeps
    teaching: the rule has to name the replacement.
    """
    from pfs_models.compilers.h3_script import RULES

    assert "never write that nothing moves" in RULES.lower()
    assert "SMALL CONTINUOUS movement" in RULES
    for replacement in ("hand rising", "shoulders settling", "slow breath"):
        assert replacement in RULES, replacement
    assert "moving at the very last frame" in RULES


def test_a_scene_that_wants_a_freeze_can_ask_for_one() -> None:
    """Scene 5 of the real brief IS a freeze: "every window, document, alert and message
    freezes". Forbidding it while asking for it hands the contradiction to the model to resolve.
    `ConstraintSet(no_freeze=False)` is how a scene says the freeze is deliberate."""
    payload = H3ScriptCompiler(llm=ScriptedLLM(GOOD)).compile(
        spec(constraints=ConstraintSet(no_text=True, no_freeze=False)), ctx()
    )
    assert prose.NO_FREEZE not in payload.prompt
    assert "no_freeze" not in payload.asserted_clauses
    # The other guards are untouched: only the freeze clause was waived.
    assert prose.NO_SPEECH in payload.prompt
    assert prose.NO_DISSOLVE in payload.prompt


def test_the_rules_separate_a_thing_stopping_from_the_shot_stopping() -> None:
    """Craft rule 10, from the real brief's scene 5: "The chaos stops instantly. Every window,
    document, alert and message freezes."

    That is a statement about the things IN the shot. Read as a statement about the shot, it
    produced a clip with a median frame-to-frame motion of 0.73 and QC escalated it. The fix is
    not to waive the freeze guard — that would be F1 wearing a creative hat — it is to say what
    keeps moving while the named things hold.
    """
    from pfs_models.compilers.h3_script import RULES

    assert "not about the shot" in RULES
    assert "say plainly what is still moving" in RULES
    assert "frozen clip whatever the brief called it" in RULES


def test_the_three_thing_limit_counts_actions_not_objects() -> None:
    """Craft rule 6, corrected after the second take of the real film came back CALM.

    The owner's verdict was exact: "v1 had a feeling of really a chaos, v2 was not like this."
    Measured, v2 was not short of MOTION -- scene 4 went from a mean frame-to-frame 13.31 to
    20.44. What it lost was DENSITY: mean spatial std fell 77.2 -> 56.5 on scene 1 and
    65.4 -> 54.8 on scene 3, and v1's fourteen overlapping floating system windows came back as
    two tidy columns of labels.

    The old wording -- "name at most three things happening at once" -- was written against a
    real failure, eleven simultaneous activities losing eight of them. But it read as a cap on
    OBJECTS as well as actions, and a brief whose whole subject is overload has to be allowed
    its crowd. A wall of windows is one thing described once, not twenty things competing for
    the limit.
    """
    from pfs_models.compilers.h3_script import RULES

    assert "distinct HUMAN ACTIONS" in RULES
    assert "does NOT count a crowd of similar repeated" in RULES
    assert "ONE thing described" in RULES
    assert "the crowd is what the overload" in RULES
    # The original failure must still be stated, or the correction re-opens it.
    assert "eleven simultaneous activities" in RULES


def test_the_rules_require_a_shot_size_chosen_from_what_must_be_visible() -> None:
    """Craft rule 11. The single biggest cause of the calm second take.

    Nothing in the brief asked for a close-up. The scene text named a hand rising to a forehead,
    a tightening brow and a slow blink -- all of it added to satisfy rule 9 -- and the model
    framed for what it was given. Scene 3 arrived as a portrait, so the column of systems, the
    stacked binders and the whole room were simply outside the frame. The first take, which said
    nothing about her face, stayed wide and held fourteen windows.

    A shot size is therefore not a stylistic choice here. It decides how much of the brief
    exists at all, so the schema asks for it first and the rules say where to get it from.
    """
    from pfs_models.compilers.h3_script import RULES, SCENE_SCHEMA

    assert "ALWAYS name the shot size" in RULES
    assert "holds a face and nothing else" in RULES
    assert "keep the face small and let the room fill the frame" in RULES
    assert "SHOT SIZE first" in SCENE_SCHEMA["properties"]["camera"]["description"]


def test_the_rules_treat_a_storyboard_panel_as_a_look_not_a_layout() -> None:
    """Craft rule 12. The reviewer's own six-panel storyboard caused this.

    Those panels are graphic-design mock-ups: pill-shaped labels in a straight column down the
    left edge, a straight row along the bottom, everything squared to the frame and evenly
    spaced. Handed to the model as a reference image, the arrangement is what came back -- two
    neat columns of glowing labels, which is a slide, not a crowded office. The panel is still
    the right reference for the place, the person and the palette; it is the wrong reference for
    where things sit.
    """
    from pfs_models.compilers.h3_script import RULES

    assert "A reference image is a LOOK, never a LAYOUT" in RULES
    assert "a grid of tidy labels is a slide, not a film" in RULES
    assert "Overload is DISORDER" in RULES
    for cue in ("different sizes", "overlapping", "half out of the", "every depth"):
        assert cue in RULES, cue


def test_the_payload_uses_reference_modes_own_field_names() -> None:
    """We were sending the WRONG MODE'S prompt shape, for every scripted clip ever generated.

    The vendor's guide gives full-reference mode six named sections -- `subject_definitions`,
    `summary`, `retention_analysis`, `detailed_description`, `overall_soundscape`,
    `non_diegetic_music`. `integrated_multimodal_description` is the field for the TEXT and
    KEYFRAME modes (T2VA / I2VA / FL2VA / L2VA). Every reference-mode clip carried the keyframe
    field name.

    The task-type prefix is a closed vocabulary too: `reference generation` covers guidance
    "without serving as a concrete frame or as the source video being edited or continued".
    """
    payload = H3ScriptCompiler(llm=ScriptedLLM(GOOD)).compile(
        spec(identity_asset_ids=("face",), reference_asset_ids=("face", "panel")), ctx()
    )
    assert "integrated_multimodal_description" not in payload.prompt
    for section in (
        "subject_definitions:",
        "summary:",
        "retention_analysis:",
        "detailed_description:",
        "overall_soundscape:",
        "non_diegetic_music:",
    ):
        assert section in payload.prompt, section
    assert "[reference generation]" in payload.prompt
    # Order matters -- the guide lists the six "in the following order".
    positions = [
        payload.prompt.index(s)
        for s in (
            "subject_definitions:",
            "summary:",
            "retention_analysis:",
            "detailed_description:",
            "overall_soundscape:",
            "non_diegetic_music:",
        )
    ]
    assert positions == sorted(positions), payload.prompt


def test_a_continuing_scene_declares_a_video_continuation() -> None:
    """The owner's revised brief made this necessary: "Scenes 1-5 must feel like one continuous
    escalation, not disconnected shots", with "hard cuts that make the early scenes feel
    unrelated" in its DO NOT SHOW list. Six independently generated clips cannot satisfy that.

    `reference_video` is a reference-family role, so it travels WITH `reference_image` -- the
    exclusivity is against `first_frame`/`last_frame`, not within the family. The guide's task
    type for it is `video continuation`: "new content continues, extends, resumes, or transitions
    from an existing source video".
    """
    llm = ScriptedLLM(GOOD)
    payload = H3ScriptCompiler(llm=llm).compile(
        spec(continues_previous=True, identity_asset_ids=("face",),
             reference_asset_ids=("face", "panel")),
        ctx(),
    )
    assert "[reference generation + video continuation]" in payload.prompt
    assert "<Video 1> is the shot immediately before this one" in payload.prompt
    assert "<Video 1> (continuation source): fully_preserved" in payload.prompt
    # The writer is told as well, and told NOT to re-establish the scene -- a shot written as if
    # the viewer had never seen the room is a new scene however the clip is joined.
    assert "CONTINUES IT" in llm.prompts[0]
    assert "Do not re-establish the scene" in llm.prompts[0]


def test_a_standalone_scene_declares_no_video_continuation() -> None:
    payload = H3ScriptCompiler(llm=ScriptedLLM(GOOD)).compile(spec(), ctx())
    assert "<Video 1>" not in payload.prompt
    assert "video continuation" not in payload.prompt


def test_the_score_is_a_separate_field_from_the_room_tone() -> None:
    """`overall_soundscape` is ambience the people could hear; `non_diegetic_music` is the score
    only the audience hears. One combined `sound` field put a scene's room tone and another
    scene's orchestral swell in the same slot, so the model had to guess which was which."""
    llm = ScriptedLLM({
        "shot": "A woman turns a page at her desk while the pile beside her keeps growing.",
        "camera": "A wide shot; the camera pushes in with small amplitude at slow speed.",
        "sound": "quiet office room tone with a printer running somewhere behind the glass",
        "music": "Sparse piano at a slow tempo, joined by low strings that keep rising.",
    })
    payload = H3ScriptCompiler(llm=llm).compile(spec(), ctx())
    assert "overall_soundscape: quiet office room tone" in payload.prompt
    assert "non_diegetic_music: Sparse piano at a slow tempo" in payload.prompt
    assert "music" in SCENE_SCHEMA["required"]
