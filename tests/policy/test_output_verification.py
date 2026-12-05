"""Stage ⑩ output verification — AC-G-07.

`clip_14b` rendered a cheeseburger that was never requested: the prompt only said "burger
box". Prompt-side constraints could not have caught it, so these tests work entirely from
what a frame classifier reports.
"""

from __future__ import annotations

import pytest

from pfs_contracts.domain.enums import Severity
from pfs_contracts.domain.values import FrameFinding
from pfs_policy import (
    RULE_NEVER_FABRICATE_FACE,
    RULE_NEVER_FABRICATE_SPEECH,
    FrameObservation,
    PolicyDecision,
    PolicyPackSpec,
    TenantPolicyEngine,
    observations_from_findings,
    verify_frame,
    verify_frames,
    verify_inspection,
)

KOSHER_BAN = "PACK-CONTENT-BAN:non_kosher_food"


def frame(**overrides: object) -> FrameObservation:
    base: dict[str, object] = {
        "clip_id": "clip_14b",
        "timestamp_s": 2.0,
        "labels": ("table", "people", "cups"),
        "caption": "colleagues at a table raising cups",
    }
    base.update(overrides)
    return FrameObservation(**base)  # type: ignore[arg-type]


def test_a_clean_clip_passes(pack: PolicyPackSpec) -> None:
    result = verify_frames(pack, [frame(), frame(timestamp_s=4.0)])
    assert result.decision is PolicyDecision.ALLOW


def test_a_cheeseburger_frame_is_caught_by_label(pack: PolicyPackSpec) -> None:
    result = verify_frames(pack, [frame(labels=("table", "cheeseburger", "fries"))])
    assert result.decision is PolicyDecision.BLOCK
    flag = result.flag(KOSHER_BAN)
    assert flag is not None
    assert "cheeseburger" in flag.evidence
    assert "non-kosher food" in flag.reason
    assert flag.subject_id == "clip_14b@2s"


def test_a_cheeseburger_frame_is_caught_by_co_occurrence(pack: PolicyPackSpec) -> None:
    """The classifier need not use the word: a beef patty plus melted cheese is enough."""
    result = verify_frames(
        pack,
        [
            frame(
                labels=("burger patty", "melted cheese", "sesame bun"),
                caption="an open box on the table",
            )
        ],
    )
    flag = result.flag(KOSHER_BAN)
    assert flag is not None
    assert "co-occurrence" in flag.evidence


def test_meat_alone_and_dairy_alone_both_pass(pack: PolicyPackSpec) -> None:
    """Neither half is banned; only the combination. A dairy company's film is full of the
    second half, so a naive matcher would block every clip."""
    assert verify_frames(pack, [frame(labels=("schnitzel", "salad"))]).is_allowed
    assert verify_frames(pack, [frame(labels=("yogurt", "milk", "cheese"))]).is_allowed


@pytest.mark.parametrize(
    ("label", "rule"),
    [
        ("pork chop", KOSHER_BAN),
        ("shrimp", KOSHER_BAN),
        ("glass of wine", "PACK-CONTENT-BAN:alcohol"),
        ("strauss yogurt cup", "PACK-CONTENT-BAN:competitor_brands"),
    ],
)
def test_other_content_bans_fire_on_frames(pack: PolicyPackSpec, label: str, rule: str) -> None:
    assert verify_frames(pack, [frame(labels=("table", label))]).has_rule(rule)


def test_a_near_miss_word_does_not_fire(pack: PolicyPackSpec) -> None:
    """Word-exact matching: "hamper" is not "ham", "porkless" is not "pork"."""
    assert verify_frames(pack, [frame(labels=("laundry hamper", "porkless sausage roll"))]).is_allowed


def test_product_mishandling_in_a_frame_is_caught(pack: PolicyPackSpec) -> None:
    result = verify_frames(
        pack, [frame(caption="a yogurt cup crushed underfoot, spilling across the floor")]
    )
    assert result.has_rule("PACK-PRODUCT-HANDLING:crushed")


def test_a_speaking_frame_is_caught_by_label(pack: PolicyPackSpec) -> None:
    result = verify_frames(pack, [frame(labels=("mouth open mid word", "people"))])
    flag = result.flag(RULE_NEVER_FABRICATE_SPEECH)
    assert flag is not None
    assert flag.overridable is True  # advisory since 2026-08-20: reported, not refused


def test_a_speaking_frame_is_caught_by_caption_verb(pack: PolicyPackSpec) -> None:
    result = verify_frames(pack, [frame(caption="a man talking to the group")])
    assert result.has_rule(RULE_NEVER_FABRICATE_SPEECH)


def test_a_rendered_face_from_a_faceless_source_is_caught(pack: PolicyPackSpec) -> None:
    result = verify_frames(
        pack,
        [frame(labels=("human face", "table"))],
        clip_id="clip_09",
        source_faces_visible=False,
    )
    flag = result.flag(RULE_NEVER_FABRICATE_FACE)
    assert flag is not None
    assert result.subject_id == "clip_09"


def test_a_rendered_face_from_a_visible_source_is_fine(pack: PolicyPackSpec) -> None:
    result = verify_frames(
        pack, [frame(labels=("human face",))], source_faces_visible=True
    )
    assert result.is_allowed


def test_the_subject_names_the_frame_that_failed(pack: PolicyPackSpec) -> None:
    flags = verify_frame(pack, frame(timestamp_s=3.5, labels=("cheeseburger",)))
    assert flags[0].subject_id == "clip_14b@3.5s"


def test_verify_frames_with_no_frames_is_allowed(pack: PolicyPackSpec) -> None:
    result = verify_frames(pack, [], clip_id="clip_01")
    assert result.is_allowed
    assert result.subject_id == "clip_01"


def test_the_engine_exposes_output_verification(engine: TenantPolicyEngine) -> None:
    result = engine.verify_output_frames([frame(labels=("cheeseburger",))], clip_id="clip_14b")
    assert not result.is_allowed
    assert result.has_rule(KOSHER_BAN)


def test_prompt_and_output_sides_share_the_ban(pack: PolicyPackSpec) -> None:
    """docs/05 §3: the same lexicon runs on both sides, or the two checks drift."""
    from pfs_contracts.domain.enums import EntryMode
    from pfs_contracts.domain.values import Prop
    from pfs_policy import verify_spec

    from .conftest import make_spec, photos_with_faces

    spec = make_spec(
        props_entering=[Prop(description="a cheeseburger", entry=EntryMode.FROM_FRAME_EDGE)]
    )
    assert verify_spec(pack, spec, photos_with_faces()).has_rule(KOSHER_BAN)
    assert verify_frames(pack, [frame(labels=("cheeseburger",))]).has_rule(KOSHER_BAN)


# --------------------------------------------- the FrameInspector seam (S7 recognises, S11 decides)


def finding(**overrides: object) -> FrameFinding:
    base: dict[str, object] = {
        "frame_index": 24,
        "timestamp_s": 2.0,
        "code": "food_visible",
        "detail": "an open box holding a cheeseburger and fries",
        "severity": Severity.BLOCKING,
    }
    base.update(overrides)
    return FrameFinding(**base)  # type: ignore[arg-type]


def test_a_finding_becomes_an_observation_that_stays_locatable() -> None:
    obs = FrameObservation.from_finding(finding(), clip_id="clip_14b")
    assert obs.where == "clip_14b@2s"
    assert obs.frame_index == 24
    assert obs.labels == ("food_visible",)
    assert "cheeseburger" in obs.caption


def test_the_cheeseburger_finding_blocks_the_clip(pack: PolicyPackSpec) -> None:
    result = verify_inspection(pack, [finding()], clip_id="clip_14b")
    assert not result.is_allowed
    flag = result.flag(KOSHER_BAN)
    assert flag is not None and flag.subject_id == "clip_14b@2s"


def test_an_inspector_that_never_says_cheeseburger_still_trips_the_ban(pack: PolicyPackSpec) -> None:
    """The recognition half need not know the tenant's rules — co-occurrence does the work."""
    result = verify_inspection(
        pack,
        [finding(code="objects", detail="a beef patty with melted cheese on a sesame bun")],
        clip_id="clip_14b",
    )
    flag = result.flag(KOSHER_BAN)
    assert flag is not None
    assert "co-occurrence" in flag.evidence


def test_a_clean_inspection_passes(pack: PolicyPackSpec) -> None:
    result = verify_inspection(
        pack, [finding(code="objects", detail="cups and a yogurt tray")], clip_id="clip_07"
    )
    assert result.is_allowed
    assert result.subject_id == "clip_07"


def test_observations_from_findings_preserves_order() -> None:
    obs = observations_from_findings(
        [finding(timestamp_s=1.0), finding(timestamp_s=3.0)], clip_id="clip_14b"
    )
    assert [o.timestamp_s for o in obs] == [1.0, 3.0]


def test_the_engine_exposes_the_inspection_seam(engine: TenantPolicyEngine) -> None:
    assert not engine.verify_inspection([finding()], clip_id="clip_14b").is_allowed
