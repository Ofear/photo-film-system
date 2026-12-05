"""The pack schema, the YAML loader, and the reference pack's fidelity to the real project."""

from __future__ import annotations

import pytest

from pfs_contracts.domain.policy import (
    BRAND_DAIRY,
    ContentBan,
    ExclusionTopic,
    PolicyPack,
    ban_id,
    topic_id,
)
from pfs_policy import (
    REFERENCE_PACK_ID,
    PackAuthoringError,
    PolicyPackSpec,
    bundled_pack_ids,
    load_pack,
    reference_pack,
)
from pfs_policy.packs import PACKS_DIR

#: Every exclusion documented in docs/05 §1 and the fixture manifest's AC-G-08 list.
DOCUMENTED_EXCLUSIONS = (
    "memorial",
    "remembrance",
    "holocaust",
    "military_visit",
    "medical",
    "safety_drill",
    "sensitive_health_cause",
    "ceremony_somber",
)
DOCUMENTED_BANS = ("non_kosher_food", "competitor_brands", "alcohol")
DOCUMENTED_FORBIDDEN_HANDLING = ("dropped", "slammed", "crushed", "thrown", "spilled", "wasted")


def test_bundled_packs_are_discoverable() -> None:
    assert bundled_pack_ids() == ("civic-remembrance", "dairyco-brand")


def test_reference_pack_reproduces_every_documented_exclusion() -> None:
    pack = reference_pack()
    assert pack.pack_id == REFERENCE_PACK_ID
    assert tuple(t.id for t in pack.exclusion_topics) == DOCUMENTED_EXCLUSIONS
    assert tuple(b.id for b in pack.content_bans) == DOCUMENTED_BANS
    assert tuple(r.id for r in pack.product_handling.forbid) == DOCUMENTED_FORBIDDEN_HANDLING
    assert pack.product_handling.require == (
        "poured",
        "raised",
        "toasted",
        "presented",
        "set_down_gently",
    )


def test_every_exclusion_topic_is_explained_and_detectable() -> None:
    """A flag with no reason cannot be shown at Gate A; a topic with no lexicon never fires."""
    for topic in reference_pack().exclusion_topics:
        assert topic.reason, topic.id
        assert topic.keywords or topic.tones, topic.id


def test_every_content_ban_is_explained_and_detectable() -> None:
    for ban in reference_pack().content_bans:
        assert ban.reason, ban.id
        assert ban.phrases or ban.combinations, ban.id


def flattened_to_ids(pack: PolicyPack) -> PolicyPack:
    """The projection with its rules reduced to bare ids, for comparison with `BRAND_DAIRY`.

    `BRAND_DAIRY` is authored with bare-id topics and bans, and this pack now carries the full
    lexicons through, so strict equality no longer holds and *must* not — the enrichment is the
    point of the CCR. Reducing to ids keeps the drift check that mattered: same rules, same
    order, and every other field equal on the nose.
    """
    return pack.model_copy(
        update={
            "exclusion_topics": tuple(topic_id(t) for t in pack.exclusion_topics),
            "content_bans": tuple(ban_id(b) for b in pack.content_bans),
        }
    )


def test_reference_pack_projects_onto_the_shared_contract() -> None:
    """The YAML is the authoring surface; `PolicyPack` is what other sections consume.

    Kept per S1's instruction: this assertion is what has been preventing drift, and the
    projection is not gone — `HandlingRule.forms`, `allowed_tones` and `description` still have
    no contract home.
    """
    projected = reference_pack().to_contract()
    assert flattened_to_ids(projected) == BRAND_DAIRY


def test_the_projection_now_carries_the_lexicons_rather_than_ids() -> None:
    """The other half of the same check: the ids match BRAND_DAIRY *and* the rules arrive whole.
    Asserting only the ids would pass a projection that had quietly dropped every lexicon."""
    projected = reference_pack().to_contract()
    topics = projected.exclusion_topics
    bans = projected.content_bans
    assert all(isinstance(t, ExclusionTopic) and t.reason for t in topics)
    assert all(isinstance(b, ContentBan) and b.reason for b in bans)

    somber = next(t for t in topics if isinstance(t, ExclusionTopic) and t.id == "ceremony_somber")
    assert "somber" in somber.tones  # the tone-only exclusion survives the trip

    kosher = next(b for b in bans if isinstance(b, ContentBan) and b.id == "non_kosher_food")
    assert "cheeseburger" in kosher.phrases
    assert len(kosher.combinations) == 2  # meat x dairy: the id alone is not enforceable


def test_a_different_tenant_has_different_exclusions(civic_pack: PolicyPackSpec) -> None:
    """The docs/05 §1 tension, as data: memorial content is this tenant's subject. If this
    ever needs a code change, an exclusion was promoted to invariant by mistake."""
    ids = {t.id for t in civic_pack.exclusion_topics}
    assert "memorial" not in ids
    assert "somber" in civic_pack.allowed_tones
    assert civic_pack.person_rules.warm_tone_only is False


def test_load_pack_accepts_a_path() -> None:
    pack = load_pack(PACKS_DIR / "dairyco-brand.yaml")
    assert pack.pack_id == "dairyco-brand"


def test_load_pack_rejects_a_missing_file() -> None:
    with pytest.raises(PackAuthoringError):
        load_pack("no-such-tenant")


def test_from_yaml_rejects_malformed_yaml() -> None:
    with pytest.raises(PackAuthoringError):
        PolicyPackSpec.from_yaml("pack_id: [unclosed\n")


def test_from_yaml_rejects_a_non_mapping() -> None:
    with pytest.raises(PackAuthoringError):
        PolicyPackSpec.from_yaml("- just\n- a list\n")


def test_from_yaml_rejects_a_wrong_shape() -> None:
    with pytest.raises(PackAuthoringError):
        PolicyPackSpec.from_yaml("pack_id: x\nexclusion_topics: 3\n")


def test_from_mapping_round_trips(pack: PolicyPackSpec) -> None:
    assert PolicyPackSpec.from_mapping(pack.model_dump()) == pack


def test_with_overrides_replaces_a_scalar_and_merges_a_block(pack: PolicyPackSpec) -> None:
    tuned = pack.with_overrides(
        {"pack_id": "dairyco-brand-eu", "composition": {"max_effect_seconds_per_transition": 0.6}}
    )
    assert tuned.pack_id == "dairyco-brand-eu"
    assert tuned.composition.max_effect_seconds_per_transition == 0.6
    assert tuned.composition.subject == "people"  # merged, not replaced
    assert pack.pack_id == "dairyco-brand"  # original untouched


def test_lookup_helpers(pack: PolicyPackSpec) -> None:
    assert pack.topic("memorial") is not None
    assert pack.topic("nope") is None
    ban = pack.ban("non_kosher_food")
    assert ban is not None and "cheeseburger" in ban.phrases
    assert pack.ban("nope") is None


def test_handling_rule_falls_back_to_its_id() -> None:
    from pfs_policy import HandlingRule

    assert HandlingRule(id="dropped").match_forms == ("dropped",)
    assert HandlingRule(id="dropped", forms=("drops",)).match_forms == ("drops",)


def test_pack_is_immutable(pack: PolicyPackSpec) -> None:
    with pytest.raises(Exception):  # noqa: B017 - pydantic raises ValidationError on frozen set
        pack.pack_id = "other"  # type: ignore[misc]


# ------------------------------------------------- the contract's bare-id shorthand


def test_a_bare_id_topic_is_accepted_and_still_explained() -> None:
    """The contract keeps `ExclusionTopicSpec = str | ExclusionTopic`, so a pack may author
    either. A bare id has no lexicon, but Gate A must still get a sentence."""
    pack = PolicyPackSpec.from_yaml("pack_id: terse\nexclusion_topics: [memorial]\n")
    topic = pack.topic("memorial")
    assert topic is not None
    assert isinstance(topic, ExclusionTopic)
    assert topic.reason
    assert topic.keywords == ()


def test_a_mixed_tuple_of_ids_and_full_rules_is_accepted() -> None:
    pack = PolicyPackSpec.from_yaml(
        "pack_id: mixed\n"
        "exclusion_topics:\n"
        "  - memorial\n"
        "  - id: military_visit\n"
        "    reason: appears to be a military visit\n"
        "    keywords: [soldier]\n"
        "content_bans:\n"
        "  - alcohol\n"
        "  - id: non_kosher_food\n"
        "    reason: non-kosher food\n"
        "    phrases: [pork]\n"
    )
    assert tuple(t.id for t in pack.topics) == ("memorial", "military_visit")
    assert tuple(b.id for b in pack.bans) == ("alcohol", "non_kosher_food")
    military = pack.topic("military_visit")
    assert military is not None and military.keywords == ("soldier",)


def test_a_bare_id_ban_still_carries_a_reason() -> None:
    pack = PolicyPackSpec.from_yaml("pack_id: terse\ncontent_bans: [alcohol]\n")
    ban = pack.ban("alcohol")
    assert ban is not None and ban.reason and ban.phrases == ()


def test_from_contract_accepts_the_shape_other_sections_hold() -> None:
    """S3 and S9 hold a `PolicyPack`, not this section's spec. Round-trip on everything the
    contract can express; the three local-only fields come from `extras` or defaults."""
    spec = PolicyPackSpec.from_contract(BRAND_DAIRY, allowed_tones=("celebratory",))
    assert spec.pack_id == "dairyco-brand"
    assert tuple(t.id for t in spec.topics) == DOCUMENTED_EXCLUSIONS
    assert tuple(b.id for b in spec.bans) == DOCUMENTED_BANS
    assert tuple(r.id for r in spec.product_handling.forbid) == DOCUMENTED_FORBIDDEN_HANDLING
    assert spec.allowed_tones == ("celebratory",)
    assert flattened_to_ids(spec.to_contract()) == BRAND_DAIRY


def test_from_contract_keeps_a_lexicon_the_pack_carries() -> None:
    enriched = BRAND_DAIRY.model_copy(
        update={
            "content_bans": (
                ContentBan(id="non_kosher_food", reason="non-kosher food", phrases=("pork",)),
            )
        }
    )
    spec = PolicyPackSpec.from_contract(enriched)
    ban = spec.ban("non_kosher_food")
    assert ban is not None and ban.phrases == ("pork",)
