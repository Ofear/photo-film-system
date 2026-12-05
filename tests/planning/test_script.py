"""Planning a film from written scenes instead of photographs.

The case that forced this: a LinkedIn teaser of six written scenes, stock images used only as
mood references, and no photograph of the thing being filmed anywhere.
"""

from __future__ import annotations

import pytest

from pfs_contracts.domain.capabilities import MINIMAX_H3, Capabilities
from pfs_contracts.domain.enums import ClipRole, GenMode
from pfs_contracts.domain.values import ConstraintSet
from pfs_planning import SceneBrief, ScriptError, plan_scripted_film
from pfs_planning.script import NOT_BEAT_DRIVEN

SCENE_TEXT = (
    "A study team member sits at a workstation in a medical-center research environment. "
    "Study documents begin to appear around her in layered floating windows."
)


def brief(scene_id: str = "scene-1", **kw: object) -> SceneBrief:
    fields: dict[str, object] = {
        "scene_id": scene_id,
        "text": SCENE_TEXT,
        "duration_s": 4,
        "reference_asset_ids": ("ref-1",),
    }
    fields.update(kw)
    return SceneBrief(**fields)  # type: ignore[arg-type]


def test_a_scene_needs_only_words_a_length_and_references() -> None:
    """The whole point of the scripted route. No occluder, no device family, no camera moves,
    no person actions — an author writes a scene, not a transition mechanism."""
    plan = plan_scripted_film((brief(),), caps=MINIMAX_H3)
    spec = plan.clips[0].spec

    assert spec.is_scripted
    assert spec.scene_text == SCENE_TEXT
    assert spec.occluder is None
    assert spec.camera == []
    assert spec.people_actions == []
    assert spec.phases == []


def test_every_scripted_clip_is_a_segment_head() -> None:
    """Not a choice. Reference roles and first_frame/last_frame are mutually exclusive on H3,
    so a scripted clip has no anchor on either side and cannot be chained — measured
    8.39 / 19.62 joins without anchors against 2.14 / 10.63 with them. One scene, one segment,
    so they all generate at once."""
    scenes = tuple(brief(f"scene-{n}") for n in range(1, 5))
    plan = plan_scripted_film(scenes, caps=MINIMAX_H3)

    assert len(plan.segments) == len(scenes)
    assert all(len(s.clip_ordinals) == 1 for s in plan.segments)
    assert not any(c.chains_from_previous for c in plan.clips)


def test_both_photo_ids_name_the_scene_so_qc_treats_it_correctly() -> None:
    """`metrics.dissolve._is_scene_change` and `metrics.coverage.is_exempt` both read exactly
    this comparison. One written scene does not change scene inside itself, so the two ids
    agreeing is what makes QC exempt it — rather than arming the dissolve check against a clip
    with no occluder to find."""
    from pfs_qc.metrics.coverage import is_exempt
    from pfs_qc.metrics.dissolve import _is_scene_change

    spec = plan_scripted_film((brief(),), caps=MINIMAX_H3).clips[0].spec
    assert spec.from_photo == spec.to_photo == "scene-1"
    assert not _is_scene_change(spec)
    assert is_exempt(spec)


def test_the_runtime_and_start_times_come_from_the_script() -> None:
    plan = plan_scripted_film(
        (brief("scene-1", duration_s=4), brief("scene-2", duration_s=7), brief("scene-3", duration_s=9)),
        caps=MINIMAX_H3,
    )
    assert plan.total_runtime_s == 20
    assert plan.duration_plan.starts_s == (0.0, 4.0, 11.0)
    # No music track, so there is no beat to quantize to. Recorded as 0.0 rather than as a
    # plausible tempo, so nobody believes a track was analysed.
    assert plan.duration_plan.beat_s == NOT_BEAT_DRIVEN


def test_a_scene_with_no_reference_image_is_planned_and_warned_about() -> None:
    """Legal, because a dark minimal card genuinely has nothing to reference. Warned about,
    because the look then comes from the words alone and will vary between takes."""
    plan = plan_scripted_film((brief(reference_asset_ids=()),), caps=MINIMAX_H3)
    assert plan.clips[0].spec.is_scripted
    assert any("no reference image" in w for w in plan.warnings)


def test_an_end_card_is_declared_not_guessed_from_being_last() -> None:
    """A frozen tail is CORRECT on an end card and QC suppresses the freeze metrics for it
    (`AC-G-05`). Inferring it from position would silently suppress them on any film whose last
    scene is an ordinary shot."""
    plan = plan_scripted_film(
        (brief("scene-1"), brief("scene-2", role=ClipRole.END_CARD)), caps=MINIMAX_H3
    )
    assert plan.clips[0].spec.role is ClipRole.BODY
    assert plan.clips[1].spec.role is ClipRole.END_CARD


def test_a_scene_with_neither_words_nor_references_is_refused() -> None:
    with pytest.raises(ScriptError, match="neither words nor a reference image"):
        plan_scripted_film((brief(text="   ", reference_asset_ids=()),), caps=MINIMAX_H3)


def test_a_duplicate_scene_id_is_refused() -> None:
    """Ids become clip keys and cache keys downstream, so two scenes sharing one is not a
    cosmetic problem."""
    with pytest.raises(ScriptError, match="duplicate scene id"):
        plan_scripted_film((brief("scene-1"), brief("scene-1")), caps=MINIMAX_H3)


def test_a_duration_the_model_will_refuse_is_raised_not_warned() -> None:
    """The next thing after planning is a paid call, and H3 takes 4-15 integer seconds. A
    warning here would be a warning nobody reads until the vendor 400s."""
    with pytest.raises(ScriptError, match="outside supported range"):
        plan_scripted_film((brief(duration_s=30),), caps=MINIMAX_H3)


def test_too_many_reference_images_is_raised_at_planning_time() -> None:
    """H3 takes at most nine. One over is a vendor 400 on a path where the caller is about to
    be billed, so it is caught before anything is spent."""
    with pytest.raises(ScriptError, match="maximum of 9"):
        plan_scripted_film(
            (brief(reference_asset_ids=tuple(f"ref-{n}" for n in range(10))),), caps=MINIMAX_H3
        )


def test_film_level_references_count_towards_the_models_ceiling() -> None:
    """The film-level and per-scene lists are added together before they are sent, so the
    ceiling has to be checked on the total. Checking only the per-scene half is how a film with
    four look references and six scene panels reaches the vendor as ten."""
    with pytest.raises(ScriptError, match="exceed the model's maximum of 9"):
        plan_scripted_film(
            (brief(reference_asset_ids=("a", "b", "c", "d", "e")),),
            caps=MINIMAX_H3,
            identity_asset_ids=("face",),
            film_asset_ids=("f1", "f2", "f3", "f4"),
        )


def test_film_level_references_are_added_to_every_scene_identity_first() -> None:
    """Order is the contract: the prose names images positionally, so the identity images must
    lead. `TransitionSpec._identity_references_lead` enforces it."""
    plan = plan_scripted_film(
        (brief("scene-1", reference_asset_ids=("panel-1",)),
         brief("scene-2", reference_asset_ids=("panel-2",))),
        caps=MINIMAX_H3,
        identity_asset_ids=("face",),
        film_asset_ids=("office",),
    )
    assert plan.clips[0].spec.reference_asset_ids == ("face", "office", "panel-1")
    assert plan.clips[1].spec.reference_asset_ids == ("face", "office", "panel-2")
    assert plan.clips[0].spec.identity_asset_ids == ("face",)


def test_the_first_scene_continues_nothing_whatever_the_brief_says() -> None:
    """There is nothing before it. A continuity clause pointing at no previous scene would tell
    the model to match a shot that does not exist."""
    plan = plan_scripted_film(
        (brief("scene-1", continues_previous=True), brief("scene-2", continues_previous=True)),
        caps=MINIMAX_H3,
        identity_asset_ids=("face",),
    )
    assert plan.clips[0].spec.continues_previous is False
    assert plan.clips[1].spec.continues_previous is True


def test_a_continuing_film_with_no_identity_reference_is_warned_about() -> None:
    """The person WILL change between scenes, because each scene is a separate generation. Said
    out loud rather than discovered in the edit."""
    plan = plan_scripted_film(
        (brief("scene-1"), brief("scene-2", continues_previous=True)), caps=MINIMAX_H3
    )
    assert any("the person will change between scenes" in w for w in plan.warnings)


def test_a_model_that_cannot_do_reference_mode_cannot_make_a_scripted_film() -> None:
    """Stated rather than degraded. A scripted scene has no source photograph, so there is
    nothing to fall back to — keyframe mode has no anchor to offer it."""
    keyframe_only = MINIMAX_H3.model_copy(update={"ref_video": False, "ref_image_max": 0})
    assert not keyframe_only.supports(GenMode.REFERENCE)
    with pytest.raises(ScriptError, match="cannot generate in reference mode"):
        plan_scripted_film((brief(),), caps=keyframe_only)


def test_an_empty_script_is_refused() -> None:
    with pytest.raises(ScriptError, match="at least one scene"):
        plan_scripted_film((), caps=MINIMAX_H3)


def test_a_scene_carrying_text_forces_the_max_resolution() -> None:
    """Hebrew garbles at 768P and renders correctly at 2K, and `text_needs_max_res` is why.
    A teaser built on eleven lines of copy must not be drafted at 768P."""
    plan = plan_scripted_film((brief(constraints=ConstraintSet(no_text=False)),),
                              caps=MINIMAX_H3, has_on_image_text=True)
    assert plan.clips[0].resolution_hint == "2K"


def test_capabilities_check_the_reference_image_count() -> None:
    """Added as a keyword with a default, so every existing call keeps its meaning."""
    caps = Capabilities(
        first_frame=True, last_frame=True, ref_image_max=3,
        resolutions=("2K",), duration_range=(4, 15), price_per_second={"2K": 0.13},
    )
    assert caps.validate_request("2K", 4, GenMode.REFERENCE, reference_images=3) == []
    assert caps.validate_request("2K", 4, GenMode.REFERENCE) == []
    problems = caps.validate_request("2K", 4, GenMode.REFERENCE, reference_images=4)
    assert problems == ["4 reference images exceeds the maximum of 3"]
