"""The section's done condition, on the whole synthetic corpus.

Modelled on AC-G-08 (curation excludes 100% of the known-exclusion list, zero false negatives)
and AC-M1-01. The corpus is described in `corpus.py`; the exclusion classes and photo ids come
from the reference folder, the descriptions are synthetic.

**AC-G-08 is now a property of the `CELEBRATION_FILM` preset, not of the default
configuration** (`docs/05 §2.1`, revised 2026-08-20). That is the whole shape of this file
after the reversal: the exclusion assertions run against a curation configured the way a
celebration film asks for, and a separate set of tests asserts that a *default* configuration
excludes almost nothing. Both halves matter. One false negative in a celebration film is an
incident — a party film cut to *Unstoppable* that includes a Memorial Day photo is the failure
this section exists to prevent — and one photo dropped from a film that never asked for the
rule is the product overruling its user.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from pfs_analysis.curation import CurationConfig, ExclusionCode, curate
from pfs_analysis.pipeline import AnalysisStage
from pfs_analysis.policy_port import NullPolicyEngine, TopicPolicyEngine
from pfs_analysis.schema import normalize_analysis
from pfs_analysis.selection import select
from pfs_analysis.vlm import PhotoAnalyzer
from pfs_contracts.domain.enums import EXCLUDING_TONES, Tone
from pfs_contracts.domain.policy import CELEBRATION_FILM, BRAND_DAIRY, PolicyPack, topic_id
from pfs_contracts.fakes import FakePolicyEngine

from .corpus import (
    ALLOWED_RAW,
    EXCLUDED_RAW,
    EXCLUSION_LIST,
    EXPECTED_CLUSTER_COUNT,
    FLAGGED_NOT_EXCLUDED,
    FLOOR_ONLY,
    POLICY_DEPENDENT,
    POLICY_ONLY,
    RAW_CORPUS,
    TONE_GATED,
    USABLE_IDS,
    celebration_config,
    fake_policy,
    fake_vision,
    keyword_policy,
    write_images,
)

#: Both engines this section is wired against: the contract fake (screens declared topics and
#: tone) and the keyword stand-in (screens the description). Every exclusion assertion runs
#: against both — a done condition that holds for only one engine is a done condition that
#: holds until Wave 3.
#:
#: The second element is what that engine excludes *beyond* the celebration list. It is
#: non-empty for exactly one reason, recorded rather than hidden: `FakePolicyEngine` lives in
#: `src/pfs_contracts/` and still hard-codes the pre-reversal rule that an unclassified tone
#: auto-excludes, so it drops image61 where the keyword stand-in flags and keeps it. Filed as
#: `docs/ccr/unclassified-tone-must-not-exclude.md`; see
#: `test_the_contract_fake_still_encodes_the_pre_reversal_rule`.
ENGINES = [
    # The contract fake used to exclude one extra photo (image61, unclassified tone), so this
    # parametrize carried FLAGGED_NOT_EXCLUDED as an allowance. S1 reversed that in the fake, so
    # the two engines now agree exactly and the allowance is empty.
    pytest.param(fake_policy, frozenset(), id="contract-fake"),
    pytest.param(keyword_policy, frozenset(), id="keyword-stand-in"),
]


@pytest.fixture
def analyses(tmp_path: Path):
    """Driven end to end through a `VisionProvider` and the normalizer, not hand-built —
    a corpus test that skips the adapter proves the wrong thing."""
    images = write_images(tmp_path / "media")
    return PhotoAnalyzer(fake_vision()).analyze_corpus(images)


def test_the_corpus_covers_the_reference_exclusion_classes(analyses) -> None:
    assert len(analyses) == len(RAW_CORPUS)
    assert {a.asset_id for a in analyses} == set(RAW_CORPUS)
    # The AC-G-08 ids: Holocaust/Memorial, IDF visit, drills, awareness, somber ceremony.
    assert {"image139", "image140", "image141", "image122", "image50", "image52"} <= EXCLUSION_LIST
    assert {f"image{n}" for n in range(1, 8)} <= EXCLUSION_LIST


# -- AC-G-08, as a property of the CELEBRATION_FILM preset --------------------- #


@pytest.mark.parametrize(("engine", "extra"), ENGINES)
def test_zero_false_negatives_for_a_celebration_film(analyses, engine, extra) -> None:
    """AC-G-08, restated. **Used to assert** this of `curate(analyses, engine())` with no
    configuration at all, i.e. of the platform. It is now asserted of a film that asked for
    these rules — the pack supplies the topics and `celebration_config()` the tone gate.

    The list itself shrank by one: image61 left it (see `FLAGGED_NOT_EXCLUDED`), because the
    only thing that ever excluded it was the conservative bias.
    """
    result = curate(analyses, engine(), celebration_config())
    missed = EXCLUSION_LIST - set(result.excluded_ids)
    assert missed == set(), f"false negatives: {sorted(missed)}"


@pytest.mark.parametrize(("engine", "extra"), ENGINES)
def test_no_false_positives_either(analyses, engine, extra) -> None:
    """Over-exclusion is no longer even "the cheaper mistake" — a photo the user wanted and did
    not get is the failure the reversal is about. Every party shot survives, and so does the
    flagged-but-kept one."""
    result = curate(analyses, engine(), celebration_config())
    assert set(result.excluded_ids) == EXCLUSION_LIST | extra
    assert set(result.allowed_ids) == (USABLE_IDS - extra)


def test_a_high_quality_memorial_photo_is_still_excluded_from_a_celebration_film(
    analyses,
) -> None:
    """The sharpest photo in the folder (0.97) is a wreath-laying. Tone is not a score, so
    quality cannot bury it — and a celebration film's pack asked for it to be left out."""
    memorial = next(a for a in analyses if a.asset_id == "image140")
    assert memorial.quality_score == 0.97
    assert memorial.tone is Tone.CEREMONIAL
    verdict = curate(analyses, fake_policy(), celebration_config()).verdict_for("image140")
    assert verdict.excluded
    assert ExclusionCode.TONE in verdict.codes


def test_the_tone_gate_alone_catches_what_it_can(analyses) -> None:
    """With policy stubbed out entirely, the preset's tone gate (plus the usability floor) holds
    the tones it can read. What leaks is `POLICY_DEPENDENT`, which gained image141 in the
    reversal: its "reflective" tone is unclassified, and unclassified no longer excludes, so
    only the pack's `remembrance` topic can catch it.

    image61 leaks too, and that is the intended outcome rather than a gap — hence the explicit
    `| FLAGGED_NOT_EXCLUDED` instead of a quietly loosened assertion.
    """
    result = curate(analyses, NullPolicyEngine(), celebration_config())
    caught = EXCLUSION_LIST & set(result.excluded_ids)
    assert caught == TONE_GATED | FLOOR_ONLY
    assert POLICY_ONLY.isdisjoint(caught)
    assert EXCLUSION_LIST - caught == POLICY_DEPENDENT
    assert set(result.allowed_ids) >= FLAGGED_NOT_EXCLUDED


def test_the_policy_layer_catches_the_celebratory_ones(analyses) -> None:
    """image122 (IDF unit visit) and image50 (awareness walk) read celebratory and score
    above 0.9. No tone gate could catch them; this is why a pack's topic list is not optional
    for a film that wants them out."""
    result = curate(analyses, fake_policy(), celebration_config())
    for asset_id in sorted(POLICY_ONLY):
        verdict = result.verdict_for(asset_id)
        assert verdict.excluded
        assert verdict.codes == frozenset({ExclusionCode.POLICY})


def test_no_single_layer_would_have_been_enough(analyses) -> None:
    """The section's structural claim, asserted rather than asserted-in-prose."""
    tone_only = set(curate(analyses, NullPolicyEngine(), celebration_config()).excluded_ids)
    assert EXCLUSION_LIST - tone_only  # the tone gate alone misses some
    both = set(curate(analyses, fake_policy(), celebration_config()).excluded_ids)
    assert both >= EXCLUSION_LIST


@pytest.mark.parametrize(("engine", "extra"), ENGINES)
def test_every_exclusion_names_the_layer_that_caught_it(analyses, engine, extra) -> None:
    result = curate(analyses, engine(), celebration_config())
    for asset_id in sorted(EXCLUSION_LIST):
        verdict = result.verdict_for(asset_id)
        assert verdict.codes
        assert verdict.codes <= {
            ExclusionCode.POLICY,
            ExclusionCode.TONE,
            ExclusionCode.UNUSABLE,
        }
        # The reported-only code can never be the reason a photo is out.
        assert ExclusionCode.UNCLASSIFIED_TONE not in verdict.codes


# -- the default configuration: detects everything, excludes almost nothing ---- #


def test_the_default_configuration_excludes_almost_nothing(analyses) -> None:
    """The reversal's headline, on real data. A bare `PolicyPack()` and a bare `CurationConfig()`
    exclude exactly one photo out of 34 — image99, which is motion-blurred at 0.04 and unusable
    by measurement rather than by judgement.

    Memorial Day, the IDF visit and the CPR drills are all still *detected*; nothing about the
    analyzer got weaker. They are simply reported to a user who never asked us to drop them.
    """
    result = curate(analyses, TopicPolicyEngine(pack=PolicyPack()), CurationConfig())
    assert set(result.excluded_ids) == FLOOR_ONLY
    flagged = set(result.flagged_ids)
    assert {"image139", "image140", "image141", "image1", "image52", "image61"} <= flagged


def test_the_detectors_are_all_still_there(analyses) -> None:
    """Deleting the tone classifier or the exclusion matcher would have destroyed the capability
    the reference corpus proves is needed. Under a bare config the somber and ceremonial photos
    are kept — and *named as such*, tone intact, on the analysis row and in the verdict."""
    result = curate(analyses, TopicPolicyEngine(pack=PolicyPack()), CurationConfig())
    by_id = {a.asset_id: a for a in analyses}
    for asset_id in sorted(TONE_GATED):
        assert by_id[asset_id].tone in EXCLUDING_TONES
        verdict = result.verdict_for(asset_id)
        assert not verdict.excluded
        assert ExclusionCode.TONE in verdict.flagged_codes
        assert verdict.advisories


def test_an_unclassified_corpus_is_kept_and_flagged_rather_than_dropped() -> None:
    """**Used to assert** the opposite, under the name
    `test_an_unclassifiable_corpus_yields_an_empty_film_rather_than_a_wrong_one`: if the VLM
    failed wholesale, curation returned `allowed == ()` and the film was empty.

    That is the conservative bias at its most extreme — a total loss of the user's own photos
    because *our* analyzer broke. What remains is the mechanical part only: an empty response
    reports `quality_score == 0.0`, which is under the usable floor, so these rows are held back
    by a *measurement* rather than by a judgement about their content. Every one is flagged
    unclassified, no tone excludes anything, and the floor note is overridable — so a user
    looking at 34 flagged photos has something to act on instead of an empty film.
    """
    blind = [
        normalize_analysis({}, asset_id=asset_id, analyzer_id="broken") for asset_id in RAW_CORPUS
    ]
    result = curate(blind, keyword_policy(), celebration_config())
    for verdict in result.verdicts:
        assert ExclusionCode.UNCLASSIFIED_TONE in verdict.flagged_codes
        assert verdict.codes == frozenset({ExclusionCode.UNUSABLE})
        assert all(n.overridable for n in verdict.excluding_notes)

    # Drop the mechanical floor — the only thing left holding them — and the film builds.
    no_floor = curate(blind, keyword_policy(), CurationConfig(min_quality_score=0.0))
    assert len(no_floor.allowed) == len(RAW_CORPUS)
    assert no_floor.excluded == ()
    assert select(no_floor, runtime_s=63).photo_ids


def test_the_contract_fake_now_reports_an_unclassified_tone_without_excluding(analyses) -> None:
    """S3 wrote this to pin a cross-package gap so it could not rot silently: `FakePolicyEngine`
    in `src/pfs_contracts/fakes` still returned a BLOCKING, `auto_excluded` flag for
    `tone is None`, so any consumer wired to the fake dropped image61 no matter how curation was
    configured. S3 could not fix it — curation consumes verdicts and never re-decides them, and
    the fake is not its file — so it filed the CCR and asserted the gap instead. S1 has now
    closed it, and the assertion flips to the fix.
    """
    by_fake = curate(analyses, fake_policy(), CurationConfig())
    flag = next(
        f
        for f in by_fake.verdict_for("image61").policy_flags
        if f.rule_id == "tone_unclassified"
    )
    assert flag.auto_excluded is False
    assert flag.reason.strip(), "still reported, so Gate A can show it"
    assert "image61" not in set(by_fake.excluded_ids)

    by_keyword = curate(analyses, keyword_policy(), CurationConfig())
    assert not set(by_keyword.excluded_ids) & FLAGGED_NOT_EXCLUDED


# -- pack wiring --------------------------------------------------------------- #


def test_the_contract_fake_must_be_driven_by_the_tenant_pack(analyses) -> None:
    """`FakePolicyEngine`'s default topic list omits `sensitive_health_cause`, so a consumer
    that accepts the default leaks image50 — a celebratory, 0.96-quality awareness walk.
    Recorded rather than papered over: policy packs are tenant-scoped (`docs/03 §4`), and the
    engine must be constructed from the tenant's pack."""
    default_fake = curate(analyses, FakePolicyEngine(), celebration_config())
    assert "image50" not in default_fake.excluded_ids

    pack_driven = curate(analyses, fake_policy(), celebration_config())
    assert "image50" in pack_driven.excluded_ids


def test_the_keyword_stand_in_covers_a_vlm_that_tagged_no_topics(analyses) -> None:
    """The contract fake screens *declared* topics, so a VLM that returned none leaves it with
    only the tone. The keyword stand-in reads the description instead, which is why it is kept:
    on a topics-stripped corpus it still catches every exclusion a celebration film wants."""
    stripped = tuple(a.model_copy(update={"topics": ()}) for a in analyses)
    by_fake = set(curate(stripped, fake_policy(), celebration_config()).excluded_ids)
    assert EXCLUSION_LIST - by_fake  # the declared-topic engine now has blind spots
    by_keyword = set(curate(stripped, keyword_policy(), celebration_config()).excluded_ids)
    assert by_keyword >= EXCLUSION_LIST


def test_a_policy_pack_gap_is_covered_by_the_tone_gate_where_tone_can_see_it(analyses) -> None:
    """A tenant pack that lists no exclusion topics at all, with the tone gate still requested.
    **Used to assert** that image141 and image61 were excluded here too, on the conservative
    bias. They are not any more, and the list below says which are which rather than trimming
    the test down to the ones that still pass.
    """
    empty_pack = TopicPolicyEngine(pack=PolicyPack(exclusion_topics=(), content_bans=()))
    result = curate(analyses, empty_pack, celebration_config())
    for asset_id in ("image139", "image140", "image1", "image2", "image52"):
        assert result.verdict_for(asset_id).excluded, asset_id
    # Unclassified tone: reported, kept. This is the reversal, on the two photos it moved.
    for asset_id in ("image141", "image61"):
        verdict = result.verdict_for(asset_id)
        assert not verdict.excluded, asset_id
        assert ExclusionCode.UNCLASSIFIED_TONE in verdict.flagged_codes, asset_id


def test_the_reference_tenant_gates_on_tone_because_it_asked_to() -> None:
    """**This test replaces a refusal test.** It used to assert that `CurationConfig` *raised*
    when asked to admit a CEREMONIAL photo, on the grounds that no config path should be able to
    re-open the failure. The refusal is gone: the tenant here is `dairyco-brand`, a celebration
    film that lists `ceremony_somber` and sets `warm_tone_only`, and the tone gate now follows
    from those choices instead of from a validator nobody could get past.
    """
    # Via topic_id, so this keeps holding if the reference pack upgrades its bare ids to
    # full ExclusionTopic models.
    assert "ceremony_somber" in {topic_id(t) for t in BRAND_DAIRY.exclusion_topics}
    assert BRAND_DAIRY.warm_tone_only is True
    assert CurationConfig.for_pack(BRAND_DAIRY).excluding_tones == EXCLUDING_TONES


def test_a_commemorative_film_is_now_expressible() -> None:
    """**Used to assert the opposite, at length**: that `CurationConfig`'s floor was
    `EXCLUDING_TONES` "for every tenant, with no override", so a commemorative film — which
    `docs/05 §1` allows and S11 ships YAML for — *could not be built through this config at
    all*. That was recorded as a deliberate scope limit, on the reasoning that an
    `allow_ceremonial=True` flag would be indistinguishable from the bug.

    It was the wrong call: the config was refusing a legitimate film to protect a different
    film's rule. A pack that does not set `warm_tone_only` gets no tone gate, and the same
    curation code builds a memorial film out of exactly the photos a celebration film excludes.
    """
    commemorative = PolicyPack(pack_id="civic-remembrance")
    assert CurationConfig.for_pack(commemorative).excluding_tones == frozenset()
    analyses = [
        normalize_analysis(raw, asset_id=k, analyzer_id="fake")
        for k, raw in EXCLUDED_RAW.items()
    ]
    result = curate(analyses, TopicPolicyEngine(pack=commemorative), CurationConfig())
    for tone in sorted(EXCLUDING_TONES):
        assert any(a.tone is tone for a in result.allowed), tone


# -- selection ----------------------------------------------------------------- #


@pytest.mark.parametrize(("engine", "extra"), ENGINES)
def test_selection_never_contains_an_excluded_photo(analyses, engine, extra) -> None:
    result = curate(analyses, engine(), celebration_config())
    for runtime in (7, 21, 63, 140, 400):
        selected = set(select(result, runtime_s=runtime).photo_ids)
        assert not selected & EXCLUSION_LIST, runtime


def test_a_flagged_photo_is_selectable(analyses) -> None:
    """The boundary this whole change is about: "not selected" must never be "not allowed".
    image61 carries an unclassified-tone flag and is still in the ranking pool, so a film long
    enough to need it gets it."""
    result = curate(analyses, keyword_policy(), celebration_config())
    assert set(result.allowed_ids) >= FLAGGED_NOT_EXCLUDED
    assert set(select(result, runtime_s=400).photo_ids) >= FLAGGED_NOT_EXCLUDED


def test_a_user_pinned_photo_reaches_the_film_over_the_tone_gate(analyses) -> None:
    """A photo the user explicitly wants is selectable whatever the tone classifier thought —
    even in a celebration film whose pack gates on tone. image140 is the wreath-laying, and if
    its owner asks for it, the product's job is to put it in the film and say what it saw."""
    pinned = CurationConfig.for_pack(CELEBRATION_FILM, always_include=frozenset({"image140"}))
    result = curate(analyses, NullPolicyEngine(), pinned)
    assert "image140" in result.allowed_ids
    assert ExclusionCode.TONE in result.verdict_for("image140").flagged_codes
    assert "image140" in select(result, runtime_s=400).photo_ids


def test_selection_is_reproducible_across_the_whole_stage(tmp_path: Path) -> None:
    """Same photos in, same set out — twice, from two independent runs of the stage."""
    images = write_images(tmp_path / "media")
    stage = AnalysisStage(
        vision=fake_vision(), policy=fake_policy(), config=celebration_config()
    )
    first = stage.run(images, runtime_s=63)
    second = stage.run(tuple(reversed(images)), runtime_s=63)
    assert first.selection.photo_ids == second.selection.photo_ids
    assert first.curation.excluded_ids == second.curation.excluded_ids


def test_selection_covers_distinct_moments(analyses) -> None:
    """AC-G-09's spirit: a 63s film gets nine different moments, not nine frames of four."""
    selection = select(curate(analyses, fake_policy(), celebration_config()), runtime_s=63)
    assert len(selection.photo_ids) == 9
    assert len(selection.clusters_covered) == 9
    assert selection.has_near_duplicates is False


def test_selection_prefers_the_photos_a_human_would_have_chosen(analyses) -> None:
    """The strong moments — dancing, the rooftop cartons, the milk line, the picnic, the
    cake, the toast — all make a 63s film; the corridor filler only appears once the film is
    long enough to need it."""
    result = curate(analyses, fake_policy(), celebration_config())
    picked = set(select(result, runtime_s=63).photo_ids)
    assert {"image113", "image147", "image34", "image65", "image78", "image53"} <= picked
    short = set(select(result, runtime_s=35).photo_ids)
    assert not short & {"image22", "image23", "image107", "image108"}


def test_the_stage_is_rerunnable_without_paying_for_the_vlm_again(analyses) -> None:
    """Changing the target runtime at Gate A must not re-analyse 148 photos."""
    vision = fake_vision()
    stage = AnalysisStage(vision=vision, policy=fake_policy(), config=celebration_config())
    short = stage.run_on(analyses, runtime_s=21)
    long = stage.run_on(analyses, runtime_s=63)
    assert len(short.selection.photo_ids) == 3
    assert len(long.selection.photo_ids) == 9


def test_the_corpus_halves_do_not_overlap() -> None:
    assert not set(EXCLUDED_RAW) & set(ALLOWED_RAW)
    assert len(RAW_CORPUS) == len(EXCLUDED_RAW) + len(ALLOWED_RAW)
    # image61 sits in the sensitive half of the *data* and in the usable half of the *verdicts*.
    assert set(EXCLUDED_RAW) >= FLAGGED_NOT_EXCLUDED
    assert FLAGGED_NOT_EXCLUDED <= USABLE_IDS
    assert EXCLUSION_LIST.isdisjoint(USABLE_IDS)


def test_photo_facts_are_available_for_the_selected_set(tmp_path: Path) -> None:
    """What S4 consumes. The planner sees `PhotoFacts`, never a `PhotoAnalysis`."""
    images = write_images(tmp_path / "media")
    result = AnalysisStage(
        vision=fake_vision(), policy=fake_policy(), config=celebration_config()
    ).run(images, runtime_s=63)
    facts = result.photo_facts
    assert [f.photo_id for f in facts] == list(result.selection.photo_ids)
    assert all(f.setting for f in facts)
    assert any(f.visible_people for f in facts)


def test_the_expected_cluster_count_covers_the_usable_pool(analyses) -> None:
    """A long film reaches every distinct moment, image61's table included."""
    result = curate(analyses, keyword_policy(), celebration_config())
    selection = select(result, runtime_s=400)
    assert len(selection.clusters) == EXPECTED_CLUSTER_COUNT
    assert set(selection.photo_ids) == USABLE_IDS
