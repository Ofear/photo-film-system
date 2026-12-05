"""Gate A's decisions, one photo at a time.

**Read the tone tests below with `docs/05 §2.1` open.** They were rewritten on 2026-08-20 when
the product owner reversed the conservative bias, and each one records what it used to assert.
The short version: curation still detects everything it ever detected, but a tone excludes a
photo only when the active `PolicyPack` asked for that, and an *unclassified* tone never
excludes at all.
"""

from __future__ import annotations

import pytest

from pfs_analysis.curation import (
    CurationConfig,
    ExclusionCode,
    curate,
    evaluate_photo,
)
from pfs_analysis.policy_port import NullPolicyEngine, PolicyFlag, TopicPolicyEngine
from pfs_analysis.schema import normalize_analysis
from pfs_contracts.domain.enums import EXCLUDING_TONES, Severity, Tone
from pfs_contracts.domain.policy import CELEBRATION_FILM, PolicyPack
from pfs_contracts.domain.values import PhotoFacts

from .corpus import RAW_CORPUS, celebration_config


def _analysis(asset_id: str, **overrides: object):
    raw = {**RAW_CORPUS[asset_id], **overrides}
    return normalize_analysis(raw, asset_id=asset_id, analyzer_id="fake")


def _plain(tone: str, **extra: object):
    raw = {
        "setting": "restaurant",
        "activity": "raising glasses",
        "tone": tone,
        "quality_score": 0.9,
        "people_count": 2,
        "faces_visible": True,
        **extra,
    }
    return normalize_analysis(raw, asset_id="synthetic", analyzer_id="v")


# -- the tone gate: reported always, deciding only when a pack asked ----------- #


@pytest.mark.parametrize("tone", ["somber", "ceremonial", "clinical"])
def test_a_gated_tone_excludes_when_the_pack_asked_for_the_gate(tone: str) -> None:
    """**Used to assert** that these three tones were excluded for every film, with no policy
    help and no way to switch it off. That was one film's editorial judgement enforced as
    platform law (`docs/05 §2.1`, revised).

    Now: the same exclusion happens, but only because `CELEBRATION_FILM` asked for it — which
    is why the config is built from a pack rather than hard-coded here.
    """
    verdict = evaluate_photo(_plain(tone), NullPolicyEngine(), celebration_config())
    assert verdict.excluded
    assert ExclusionCode.TONE in verdict.codes


@pytest.mark.parametrize("tone", ["somber", "ceremonial", "clinical"])
def test_the_same_tone_is_only_reported_when_no_pack_asked(tone: str) -> None:
    """The other half of the reversal, and the reason `EXCLUDING_TONES` stays in the contract as
    a *named set* rather than a rule: a documentary or a memorial film wants exactly these
    photos. A bare config keeps them and still tells the user what it saw."""
    verdict = evaluate_photo(_plain(tone), NullPolicyEngine(), CurationConfig())
    assert not verdict.excluded
    assert ExclusionCode.TONE in verdict.flagged_codes
    assert verdict.advisories
    assert not any(a.startswith("excluded") for a in verdict.advisories)


def test_an_unclassified_tone_is_flagged_and_kept() -> None:
    """**Used to assert** `verdict.excluded` with an `UNCLASSIFIED_TONE` code, justified as
    conservative bias: "the cost of a wrongly excluded photo is one missing face; the cost of a
    wrongly included one is an incident".

    Reversed on 2026-08-20. That cost argument only worked from the platform's side of the
    table — from the user's, a photo silently dropped is a decision they never got to make, and
    the photo was dropped because *our* classifier was unsure, not because anything was wrong
    with it. The flag survives the reversal because "we could not classify this photo's tone" is
    real information for Gate A; it just does not decide.
    """
    verdict = evaluate_photo(_plain("reflective"), NullPolicyEngine())
    assert not verdict.excluded
    assert ExclusionCode.UNCLASSIFIED_TONE in verdict.flagged_codes
    assert ExclusionCode.UNCLASSIFIED_TONE not in verdict.codes
    assert verdict.advisories[0].startswith("flagged: we could not classify")


def test_an_unclassified_tone_is_kept_even_under_the_celebration_preset() -> None:
    """The strongest form of the new rule: the preset that *does* gate on tone still cannot
    exclude a photo for a tone nobody managed to read. `EXCLUDING_TONES` is a set of tones, and
    `None` is not a tone — the gate is closed by the type, not by a check.
    """
    assert None not in set(Tone)
    verdict = evaluate_photo(_plain("reflective"), NullPolicyEngine(), celebration_config())
    assert not verdict.excluded
    assert ExclusionCode.UNCLASSIFIED_TONE in verdict.flagged_codes


@pytest.mark.parametrize("tone", ["celebratory", "neutral"])
def test_warm_tones_pass_under_either_configuration(tone: str) -> None:
    assert not evaluate_photo(_plain(tone), NullPolicyEngine()).excluded
    assert not evaluate_photo(_plain(tone), NullPolicyEngine(), celebration_config()).excluded


def test_quality_does_not_bury_tone() -> None:
    """The reason tone is a first-class field rather than a score: a 1.0-quality somber photo
    is still *identified* as somber, whatever the film then does with it. Under the celebration
    preset it is excluded; under a bare config it is flagged and kept — and in both cases the
    tone survived the ranking."""
    sharp_and_somber = _plain("somber", quality_score=1.0, aesthetic_score=1.0)
    assert evaluate_photo(sharp_and_somber, NullPolicyEngine(), celebration_config()).excluded
    reported = evaluate_photo(sharp_and_somber, NullPolicyEngine(), CurationConfig())
    assert not reported.excluded
    assert ExclusionCode.TONE in reported.flagged_codes


def test_the_tone_gate_is_read_off_the_pack_not_hard_coded() -> None:
    """`warm_tone_only` is the pack's request for a tone gate. A bare `PolicyPack()` asks for
    none, which is what makes "excludes nothing by default" a property of the contract rather
    than a promise in a docstring."""
    assert CurationConfig.for_pack(PolicyPack()).excluding_tones == frozenset()
    assert CurationConfig.for_pack(CELEBRATION_FILM).excluding_tones == EXCLUDING_TONES


def test_a_film_may_gate_on_any_tone_it_chooses() -> None:
    """**Used to assert the opposite**: a `_no_forbidden_tone_can_be_allowed` validator refused
    any config whose allowlist contained a somber, ceremonial or clinical tone, so a
    commemorative film could not be expressed at all — recorded at the time as a deliberate
    scope limit.

    The denylist has no forbidden value, so the same code now builds either film. A memorial
    film gating out *celebratory* photos is a legitimate request, not a bug to refuse.
    """
    memorial_film = CurationConfig(excluding_tones=frozenset({Tone.CELEBRATORY}))
    assert evaluate_photo(_plain("celebratory"), NullPolicyEngine(), memorial_film).excluded
    assert not evaluate_photo(_plain("somber"), NullPolicyEngine(), memorial_film).excluded


def test_a_pinned_photo_survives_the_gate_the_user_would_otherwise_lose_it_to() -> None:
    """"Not selected" may never be dressed up as "not allowed". A user who explicitly wants a
    photo keeps it whatever the tone classifier thought, and still sees the flag."""
    cfg = CurationConfig.for_pack(CELEBRATION_FILM, always_include=frozenset({"synthetic"}))
    verdict = evaluate_photo(_plain("somber"), NullPolicyEngine(), cfg)
    assert not verdict.excluded
    assert ExclusionCode.TONE in verdict.flagged_codes


# -- the policy layer ---------------------------------------------------------- #


def test_policy_verdicts_are_consumed_verbatim() -> None:
    verdict = evaluate_photo(_analysis("image122"), TopicPolicyEngine())
    assert verdict.excluded
    assert ExclusionCode.POLICY in verdict.codes
    assert verdict.policy_flags
    assert verdict.notes[0].rule_id == "exclusion_topic:military_visit"


def test_a_celebratory_policy_hit_is_still_excluded() -> None:
    """image122 and image50 read celebratory and score above 0.9. Tone alone cannot save
    them, which is why the policy layer is not optional."""
    for asset_id in ("image122", "image50"):
        analysis = _analysis(asset_id)
        assert analysis.tone is Tone.CELEBRATORY
        assert analysis.quality_score > 0.9
        assert evaluate_photo(analysis, TopicPolicyEngine()).excluded


def test_curation_screens_photo_facts_not_its_own_type() -> None:
    """The protocol takes `PhotoFacts`, so curation must hand over the converted facts —
    including the tone, or a conforming engine is blind to the field it screens on."""

    class Recorder:
        pack_id = "test"

        def __init__(self) -> None:
            self.seen: list[PhotoFacts] = []

        def evaluate_photo(self, facts: PhotoFacts) -> tuple[PolicyFlag, ...]:
            self.seen.append(facts)
            return ()

    recorder = Recorder()
    evaluate_photo(_analysis("image140"), recorder)
    facts = recorder.seen[0]
    assert isinstance(facts, PhotoFacts)
    assert facts.photo_id == "image140"
    assert facts.tone is Tone.CEREMONIAL
    assert "memorial" in facts.topics


def test_curation_does_not_re_decide_a_policy_flag() -> None:
    """An engine that returns nothing gets no second-guessing from curation — the tone gate
    is independent, not a re-run of policy."""

    class FlagsEverything:
        pack_id = "test"

        def evaluate_photo(self, facts: PhotoFacts) -> tuple[PolicyFlag, ...]:
            return (
                PolicyFlag(rule_id="custom:rule", severity=Severity.BLOCKING, reason="because"),
            )

    verdict = evaluate_photo(_plain("celebratory"), FlagsEverything())
    assert verdict.excluded
    assert verdict.notes[0].rule_id == "custom:rule"
    assert "because" in verdict.notes[0].explanation


def test_a_non_blocking_flag_does_not_exclude() -> None:
    class Cosmetic:
        pack_id = "test"

        def evaluate_photo(self, facts: PhotoFacts) -> tuple[PolicyFlag, ...]:
            return (PolicyFlag(rule_id="c", severity=Severity.COSMETIC, reason="minor"),)

    verdict = evaluate_photo(_plain("celebratory"), Cosmetic())
    assert not verdict.excluded
    assert verdict.policy_flags  # still recorded


def test_an_overridden_flag_stops_excluding_but_stays_on_the_record() -> None:
    class Overridden:
        pack_id = "test"

        def evaluate_photo(self, facts: PhotoFacts) -> tuple[PolicyFlag, ...]:
            return (
                PolicyFlag(
                    rule_id="exclusion_topic:memorial",
                    severity=Severity.BLOCKING,
                    reason="looks like a memorial",
                    overridden_by="user-7",
                ),
            )

    verdict = evaluate_photo(_plain("celebratory"), Overridden())
    assert not verdict.excluded
    assert verdict.policy_flags[0].overridden_by == "user-7"


# -- explanations and usability ------------------------------------------------ #


def test_every_exclusion_is_explained() -> None:
    """'Flags are explained' is a design requirement, not a nicety: the user has to be able
    to override knowingly (docs/05 §2.4)."""
    result = curate(
        [normalize_analysis(raw, asset_id=k, analyzer_id="fake") for k, raw in RAW_CORPUS.items()],
        TopicPolicyEngine(),
    )
    for verdict in result.verdicts:
        if verdict.excluded:
            assert verdict.reasons
            for reason in verdict.reasons:
                assert reason.startswith("excluded: ")
                assert len(reason) > len("excluded: ")


def test_unusable_frames_are_excluded_by_the_floor_only() -> None:
    verdict = evaluate_photo(_analysis("image99"), TopicPolicyEngine())
    assert verdict.codes == frozenset({ExclusionCode.UNUSABLE})
    assert verdict.notes[0].overridable is True
    assert verdict.notes[0].severity is Severity.DEGRADING


def test_quality_above_the_floor_is_ranking_not_exclusion() -> None:
    """A bar here would quietly turn curation into a beauty contest and starve the runtime
    target — image22 is dull filler at 0.35 and stays available."""
    assert not evaluate_photo(_analysis("image22"), TopicPolicyEngine()).excluded


def test_photos_without_people_are_kept_by_default() -> None:
    """An empty buffet room is a legitimate establishing shot."""
    assert not evaluate_photo(_analysis("image107"), TopicPolicyEngine()).excluded


def test_require_people_excludes_empty_frames_when_asked() -> None:
    verdict = evaluate_photo(
        _analysis("image107"), TopicPolicyEngine(), CurationConfig(require_people=True)
    )
    assert verdict.excluded
    assert verdict.notes[0].rule_id == "composition:no_people"


def test_both_layers_can_fire_on_one_photo() -> None:
    """A Holocaust Remembrance photo in a *celebration* film trips both the pack's topic list
    and the tone gate that same pack asked for. Under a bare config the policy layer alone
    excludes it and the tone is reported — the layers are still independent, they are just both
    the tenant's own rules now."""
    both = evaluate_photo(_analysis("image139"), TopicPolicyEngine(), celebration_config())
    assert {ExclusionCode.POLICY, ExclusionCode.TONE} <= both.codes

    default = evaluate_photo(_analysis("image139"), TopicPolicyEngine(), CurationConfig())
    assert default.codes == frozenset({ExclusionCode.POLICY})
    assert ExclusionCode.TONE in default.flagged_codes


# -- corpus-level bookkeeping -------------------------------------------------- #


def test_curate_partitions_the_corpus_exactly() -> None:
    analyses = [
        normalize_analysis(raw, asset_id=k, analyzer_id="fake") for k, raw in RAW_CORPUS.items()
    ]
    result = curate(analyses, TopicPolicyEngine())
    assert len(result.verdicts) == len(RAW_CORPUS)
    assert set(result.allowed_ids) | set(result.excluded_ids) == set(RAW_CORPUS)
    assert not set(result.allowed_ids) & set(result.excluded_ids)


def test_curate_is_order_independent() -> None:
    analyses = [
        normalize_analysis(raw, asset_id=k, analyzer_id="fake") for k, raw in RAW_CORPUS.items()
    ]
    forward = curate(analyses, TopicPolicyEngine())
    backward = curate(list(reversed(analyses)), TopicPolicyEngine())
    assert forward.allowed_ids == backward.allowed_ids
    assert forward.excluded_ids == backward.excluded_ids


def test_verdict_lookup_raises_for_an_unknown_asset() -> None:
    result = curate([_plain("celebratory")], NullPolicyEngine())
    assert result.verdict_for("synthetic").asset_id == "synthetic"
    with pytest.raises(KeyError):
        result.verdict_for("nope")
