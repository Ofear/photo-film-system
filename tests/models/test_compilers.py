"""Compiler behaviour that is not covered by reproducing a shipped prompt."""

from __future__ import annotations

from pathlib import Path

import pytest

from pfs_contracts.domain.enums import (
    Amplitude,
    BrightnessClass,
    CameraVerb,
    ClipRole,
    CoverageMode,
    DeviceFamily,
    EntryMode,
    GenMode,
    OccluderKind,
    Speed,
)
from pfs_contracts.domain.policy import BRAND_DAIRY, PolicyPack
from pfs_contracts.domain.spec import ClipContext, Occluder, PersonAction, TransitionSpec
from pfs_contracts.domain.values import ActionPhase, CameraMove, ConstraintSet
from pfs_models import H3KeyframeCompiler, H3ReferenceCompiler
from pfs_models.compilers.h3_keyframe import MAX_RESOLUTION, alignment_header
from pfs_models.prose import ProseViolation

from .reference_specs import clip_15_spec, clip_17_spec, context

# --------------------------------------------------------------------------- #
# Format
# --------------------------------------------------------------------------- #


def test_alignment_header_uses_the_two_decimal_vendor_format() -> None:
    """The format that shipped 23 clips, from `batch_walk.py::header`."""
    assert alignment_header(6) .endswith("aligns with the 6.00-second mark of the target video.")


def test_payload_carries_the_request_body_and_a_stable_prompt_hash() -> None:
    payload = H3KeyframeCompiler().compile(clip_15_spec(), context(3))
    again = H3KeyframeCompiler().compile(clip_15_spec(), context(3))

    assert payload.mode is GenMode.KEYFRAME
    assert payload.body["model"] == "MiniMax-H3"
    assert payload.body["ratio"] == "adaptive"
    assert payload.body["duration"] == 5
    assert payload.prompt_sha256 == again.prompt_sha256


def test_asserted_clauses_are_recorded_for_the_ledger() -> None:
    """So the ledger can answer "did the prompts that passed QC carry the no-hold clause?"
    without regex over prose."""
    payload = H3KeyframeCompiler().compile(clip_17_spec(), context(9))
    assert "no_freeze" in payload.asserted_clauses
    assert "change_while_occluded" in payload.asserted_clauses
    assert "eyeline_motivated_camera" in payload.asserted_clauses
    assert "landing_in_motion" in payload.asserted_clauses


# --------------------------------------------------------------------------- #
# V11 in prose: compile from the resolved frame, never the source photo
# --------------------------------------------------------------------------- #


def test_a_chained_clip_cannot_be_compiled_without_the_previous_ending() -> None:
    """19b's opening was written from the source photo and H3 landed a man holding a wooden
    plaque that was never in the original."""
    ctx = ClipContext(position_in_film=(7, 23), policy=BRAND_DAIRY, prev_clip_ending=None)
    with pytest.raises(ProseViolation, match="prev_clip_ending"):
        H3KeyframeCompiler().compile(clip_15_spec(), ctx)


def test_the_first_clip_of_a_film_needs_no_previous_ending() -> None:
    ctx = ClipContext(position_in_film=(1, 23), policy=BRAND_DAIRY)
    prompt = H3KeyframeCompiler().compile(clip_15_spec(), ctx).prompt
    assert "The shot begins exactly on the scene established by Picture 1." in prompt


# --------------------------------------------------------------------------- #
# Roles and resolution
# --------------------------------------------------------------------------- #


def _end_card() -> TransitionSpec:
    return TransitionSpec(
        from_photo="dairycohouse",
        to_photo="logo_card",
        role=ClipRole.END_CARD,
        duration_s=5,
        device_family=DeviceFamily.OBJECT_OCCLUSION,
        occluder=Occluder(
            kind=OccluderKind.VAPOUR,
            source_object="a very large dense brilliant white cloud",
            entry=EntryMode.FROM_FRAME_EDGE,
            brightness_class=BrightnessClass.BRIGHT,
            coverage=CoverageMode.FULL_FRAME,
        ),
        camera=[CameraMove(verb=CameraVerb.PULL_OUT, amplitude=Amplitude.SMALL, speed=Speed.SLOW)],
        soundscape="Open sky wind",
        constraints=ConstraintSet(no_text=False, no_freeze=True),
    )


def test_end_card_locks_instead_of_forbidding_a_hold() -> None:
    """A frozen final second is correct here (AC-G-05), and G4's lock measured
    pixel-stationary for 3.1s with a landing diff of 0.79. "Fixing" it would break it."""
    prompt = H3KeyframeCompiler().compile(_end_card(), context(23)).prompt

    assert "There is no static hold at any point" not in prompt
    assert "the composition is completely locked" in prompt
    assert "does not move, does not drift, does not rotate and does not change size" in prompt


def test_a_text_bearing_clip_is_forced_to_max_resolution() -> None:
    """Hebrew garbles at 768P and renders correctly at 2K."""
    payload = H3KeyframeCompiler(resolution="768P").compile(_end_card(), context(23))
    assert payload.resolution == MAX_RESOLUTION
    assert payload.body["resolution"] == MAX_RESOLUTION
    assert "never distorted, warped, duplicated, misspelled" in payload.prompt


def test_a_draft_clip_stays_at_the_draft_resolution() -> None:
    """Draft-first at 768P is the default flow: an attempt costs the user 1 credit/second
    instead of 1.6."""
    payload = H3KeyframeCompiler(resolution="768P").compile(clip_15_spec(), context(3))
    assert payload.resolution == "768P"


def test_hard_cut_carries_no_occluder_prose() -> None:
    spec = TransitionSpec(
        from_photo="a",
        to_photo="b",
        role=ClipRole.HARD_CUT,
        duration_s=4,
        device_family=DeviceFamily.TEMPORAL,
        occluder=None,
        people_actions=[PersonAction(who="everyone", action="keeps moving", covers_group=True)],
    )
    prompt = H3KeyframeCompiler().compile(spec, context(4)).prompt
    assert "fills the lens" not in prompt
    assert "narrow into the composition of Picture 2" in prompt


def test_a_compiler_refuses_to_write_prose_for_a_banned_occluder() -> None:
    """Confetti (clip 12) and a light bloom (16) both produced the dissolve the user rejected.
    V1 rejects them at Gate B; the compiler must not be a second, silent path."""
    spec = TransitionSpec(
        from_photo="a",
        to_photo="b",
        role=ClipRole.BODY,
        duration_s=5,
        device_family=DeviceFamily.OBJECT_OCCLUSION,
        occluder=Occluder(
            kind=OccluderKind.PARTICLE,
            source_object="a swirl of coloured confetti",
            entry=EntryMode.NATIVE_TO_SCENE,
            brightness_class=BrightnessClass.BRIGHT,
        ),
        people_actions=[PersonAction(who="everyone", action="keeps moving", covers_group=True)],
    )
    with pytest.raises(ProseViolation, match="cannot hide a scene change"):
        H3KeyframeCompiler().compile(spec, context(5))


def test_a_speech_action_from_the_planner_is_refused_not_rendered() -> None:
    """V6 catches this at Gate B, but the compiler is the last gate before a paid endpoint."""
    spec = TransitionSpec(
        from_photo="a",
        to_photo="b",
        role=ClipRole.BODY,
        duration_s=5,
        device_family=DeviceFamily.CAMERA_MOTION,
        occluder=None,
        people_actions=[
            PersonAction(who="the man in the grey t-shirt", action="leans in mid-sentence")
        ],
    )
    with pytest.raises(ProseViolation, match="banned speech verb"):
        H3KeyframeCompiler().compile(spec, context(5))


# --------------------------------------------------------------------------- #
# Reference mode
# --------------------------------------------------------------------------- #


def _reference_spec() -> TransitionSpec:
    """The Doron running shot (G8): 15s, one take, a real face, reference mode."""
    return TransitionSpec(
        from_photo="doron_face",
        to_photo="dairy_entrance_night",
        role=ClipRole.OPENER,
        duration_s=15,
        device_family=DeviceFamily.CONTINUOUS_TRAVEL,
        occluder=None,
        camera=[CameraMove(verb=CameraVerb.TRACKING, amplitude=Amplitude.MEDIUM, speed=Speed.MODERATE)],
        people_actions=[
            PersonAction(who="the runner", action="breathing hard and running steadily")
        ],
        phases=[
            ActionPhase(
                description="a slow establishing creep along the empty asphalt road, with "
                "absolutely nobody visible in frame — no runner, no legs, no shoes and no "
                "human shadow anywhere in the picture",
                approx_seconds=4.0,
            ),
            ActionPhase(
                description="the runner's shoes and lower legs enter the bottom of frame; from "
                "here the camera is IN FRONT of him and travels backward ahead of him at his "
                "exact pace, and must never be positioned behind him",
                approx_seconds=2.0,
            ),
            ActionPhase(
                description="the camera tilts up to hold on his bib, printed with 'dairyco', a "
                "large '1' and 'rehovot'",
                approx_seconds=2.5,
            ),
            ActionPhase(
                description="the camera rises to reveal his face and settles beside him as he "
                "approaches the illuminated dairy entrance",
                approx_seconds=6.5,
            ),
        ],
        soundscape="Ambient night quiet with footsteps and heavy effortful breathing",
        constraints=ConstraintSet(no_text=False),
    )


def _reference_compiler() -> H3ReferenceCompiler:
    return H3ReferenceCompiler(
        reference_image_count=3, has_reference_video=True, continues_previous_video=True
    )


def test_reference_mode_locks_style_identity_and_direction() -> None:
    prompt = _reference_compiler().compile(
        _reference_spec(), ClipContext(position_in_film=(1, 3), policy=PolicyPack())
    ).prompt

    assert "Match Video 1 exactly for camera movement" in prompt
    assert "must be indistinguishable from it" in prompt
    assert "Use the exact same face, head shape, skin tone and build as Image 1, Image 2 and Image 3" in prompt
    assert "must never reverse its pan or dolly direction at any point" in prompt


def test_reference_mode_emits_timestamped_beats() -> None:
    """An earlier theory that timestamps cause jump cuts did not hold up — the version with
    `0-4s:` blocks has the best cinematography in the reference project."""
    prompt = _reference_compiler().compile(
        _reference_spec(), ClipContext(position_in_film=(1, 3), policy=PolicyPack())
    ).prompt

    assert "0-4s:" in prompt
    assert "4-6s:" in prompt
    assert "6-8.5s:" in prompt
    assert "8.5-15s:" in prompt


def test_reference_mode_has_no_picture_2_so_it_uses_the_alive_clause() -> None:
    """Reference mode does not pin a final anchor, so the landing template is unavailable and
    the tail is defended by an explicit "still alive at the very last frame" instead."""
    prompt = _reference_compiler().compile(
        _reference_spec(), ClipContext(position_in_film=(1, 3), policy=PolicyPack())
    ).prompt

    assert "Picture 2" not in prompt
    assert "integrated_multimodal_description" not in prompt  # three-field format is keyframe-only
    assert "still alive and moving at the very last frame" in prompt
    assert "the runner breathing hard and running steadily" in prompt


def test_reference_mode_capitalises_latin_on_image_text() -> None:
    prompt = _reference_compiler().compile(
        _reference_spec(), ClipContext(position_in_film=(1, 3), policy=PolicyPack())
    ).prompt
    assert "'DAIRYCO'" in prompt
    assert "'REHOVOT'" in prompt
    assert "'dairyco'" not in prompt


def test_reference_mode_enumerates_continuity_rather_than_asserting_it() -> None:
    """G9: every continuity dimension is listed — person, wardrobe, hour, grade, DoF, grain,
    height, ambience — instead of being summarised as "continue the scene"."""
    prompt = _reference_compiler().compile(
        _reference_spec(), ClipContext(position_in_film=(2, 3), policy=PolicyPack())
    ).prompt
    for dimension in ("the same wardrobe", "the same hour of day", "the same colour grade", "film grain"):
        assert dimension in prompt


def test_no_style_lock_prose_when_no_reference_video_was_attached() -> None:
    """A lock that names an attachment which was not sent is worse than no lock."""
    prompt = H3ReferenceCompiler(reference_image_count=1).compile(
        _reference_spec(), ClipContext(position_in_film=(1, 3), policy=PolicyPack())
    ).prompt
    assert "Video 1" not in prompt
    assert "Image 1" in prompt


# --------------------------------------------------------------------------- #
# Contract alignment (CCR-M-01 landed)
# --------------------------------------------------------------------------- #


def test_the_payload_is_the_contract_type_not_a_local_one() -> None:
    """`pfs_models/payload.py` is deleted; `ModelPayload` comes from contracts."""
    import importlib

    from pfs_contracts.domain.values import ModelPayload

    payload = H3KeyframeCompiler().compile(clip_15_spec(), context(3))
    assert type(payload) is ModelPayload
    assert payload.attachments == ()  # paths, filled by the adapter; never data URIs
    with pytest.raises(ModuleNotFoundError):
        importlib.import_module("pfs_models.payload")


def test_both_compilers_satisfy_the_contract_protocol() -> None:
    from pfs_contracts.protocols import PromptCompiler

    assert isinstance(H3KeyframeCompiler(), PromptCompiler)
    assert isinstance(H3ReferenceCompiler(), PromptCompiler)


def test_the_ledger_copy_holds_paths_not_transmitted_data_uris(tmp_path: Path) -> None:
    """The ruling S1 granted: a 2K anchor is ~5 MB of base64, and storing two per generation
    would make the Prompt Ledger unqueryable, which is its entire value."""
    from pfs_contracts.conformance import minimal_clip_spec
    from pfs_models import MiniMaxH3Adapter
    from pfs_models.minimax import RecordedTransport

    spec = minimal_clip_spec(tmp_path)
    adapter = MiniMaxH3Adapter(api_key="not-a-real-key", transport=RecordedTransport())
    payload = adapter.compile(spec, ClipContext(position_in_film=(1, 1), policy=PolicyPack()))

    assert spec.first_frame in payload.attachments
    assert not any("base64" in str(p) for p in payload.attachments)


# --------------------------------------------------------------------------- #
# V6 now scans `who` and `source_object` upstream. Our own gate must too, because
# both are copied verbatim into the prompt and both come out of vision output.
# --------------------------------------------------------------------------- #


def test_a_speech_descriptor_in_who_is_caught_by_our_own_gate() -> None:
    """A vision model describing someone as "the woman answering the phone" would put that
    phrase straight into the prompt. The contract checks the spec; we check the output."""
    spec = TransitionSpec(
        from_photo="a",
        to_photo="b",
        role=ClipRole.BODY,
        duration_s=5,
        device_family=DeviceFamily.CAMERA_MOTION,
        occluder=None,
        people_actions=[
            PersonAction(who="the woman answering the phone", action="turning to look right")
        ],
    )
    with pytest.raises(ProseViolation, match="banned speech verb"):
        H3KeyframeCompiler().compile(spec, context(5))


def test_a_speech_descriptor_in_the_occluder_object_is_caught_too() -> None:
    spec = TransitionSpec(
        from_photo="a",
        to_photo="b",
        role=ClipRole.BODY,
        duration_s=5,
        device_family=DeviceFamily.OBJECT_OCCLUSION,
        occluder=Occluder(
            kind=OccluderKind.CLOTH,
            source_object="the coat of the man shouting at the door",
            entry=EntryMode.FROM_FRAME_EDGE,
            brightness_class=BrightnessClass.BRIGHT,
        ),
        people_actions=[PersonAction(who="everyone", action="keeps moving", covers_group=True)],
    )
    with pytest.raises(ProseViolation, match="banned speech verb"):
        H3KeyframeCompiler().compile(spec, context(5))
