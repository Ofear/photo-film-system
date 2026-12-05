"""The real engine passes the same suite as the fake (AC-C-07).

`docs/08` Rule 3: a fake that's easier than reality is a lie nine sections inherit. Here the
lie would be about which photos are allowed into a celebration film, so the suite is run
against the real engine *and* against `FakePolicyEngine`, in one file, so a divergence shows
up as two results side by side.
"""

from __future__ import annotations

import pytest

from pfs_contracts.conformance import PolicyEngineConformance
from pfs_contracts.domain.enums import EXCLUDING_TONES, Severity, Tone
from pfs_contracts.domain.values import PhotoFacts
from pfs_contracts.fakes import FakePolicyEngine
from pfs_contracts.protocols import PolicyEngine as PolicyEngineProtocol
from pfs_policy import TenantPolicyEngine, reference_pack


def _engine() -> TenantPolicyEngine:
    return TenantPolicyEngine(reference_pack(), environ={})


class TestRealPolicyEngineConformance(PolicyEngineConformance):
    """The reference tenant. A tenant whose pack accepts `somber` — `civic-remembrance` —
    would legitimately answer differently on tone, which is the docs/05 §1 split, not a
    conformance failure; the celebration-film tenant is the one the suite describes."""

    def make_engine(self) -> PolicyEngineProtocol:
        return _engine()


class TestFakePolicyEngineConformance(PolicyEngineConformance):
    """Run against the fake too, so 'both pass the same suite' is visible rather than
    claimed."""

    def make_engine(self) -> PolicyEngineProtocol:
        return FakePolicyEngine()


def facts(**kw: object) -> PhotoFacts:
    return PhotoFacts(photo_id="p", setting="hall", **kw)  # type: ignore[arg-type]


def test_the_engine_satisfies_the_protocol() -> None:
    assert isinstance(_engine(), PolicyEngineProtocol)
    assert _engine().pack_id == "dairyco-brand"


@pytest.mark.parametrize("tone", sorted(EXCLUDING_TONES))
def test_every_excluding_tone_is_at_least_as_strict_as_the_fake(tone: Tone) -> None:
    """More permissive than the fake is a bug. Equal or stricter is fine."""
    fake_flags = FakePolicyEngine().evaluate_photo(facts(tone=tone))
    real_flags = _engine().evaluate_photo(facts(tone=tone))
    assert any(f.auto_excluded for f in fake_flags)
    assert any(f.auto_excluded for f in real_flags)


@pytest.mark.parametrize("topic", sorted(FakePolicyEngine().excluded_topics))
def test_every_topic_the_fake_excludes_the_engine_excludes(topic: str) -> None:
    real_flags = _engine().evaluate_photo(facts(tone=Tone.CELEBRATORY, topics=(topic,)))
    assert any(f.auto_excluded for f in real_flags), topic
    assert all(f.reason.startswith("excluded: ") for f in real_flags)


def test_flags_are_the_contract_shape_with_the_reason_attached() -> None:
    flags = _engine().evaluate_photo(facts(tone=None))
    assert len(flags) == 1
    flag = flags[0]
    assert flag.rule_id == "POLICY-TONE-UNCLASSIFIED"
    assert flag.severity is Severity.COSMETIC  # reported, not excluded (2026-08-20)
    assert flag.auto_excluded is False  # reported, not excluded (2026-08-20)
    assert flag.overridden_by is None
    assert "could not be classified" in flag.reason


def test_a_degrading_flag_is_recorded_without_excluding() -> None:
    """`auto_excluded` is not "a flag exists": a DEGRADING finding is shown and kept."""
    from pfs_policy import PolicyFlag

    flag = PolicyFlag(rule_id="PACK-X", reason="soft", severity=Severity.DEGRADING)
    assert flag.to_contract_flag().auto_excluded is False


def test_an_overridden_flag_reports_its_author_and_stops_excluding() -> None:
    from pfs_policy import PolicyFlag

    flag = PolicyFlag(rule_id="PACK-X", reason="hard").override(
        by="ofir@dairyco.example", justification="approved at Gate A"
    )
    contract_flag = flag.to_contract_flag()
    assert contract_flag.auto_excluded is False
    assert contract_flag.overridden_by == "ofir@dairyco.example"


def test_evaluate_photo_reads_the_tone_and_topics_off_photo_facts() -> None:
    """No adapter call needed any more: `PhotoFacts` carries them since the CCR landed."""
    allowed = _engine().evaluate_photo(facts(tone=Tone.CELEBRATORY))
    assert allowed == ()
    flagged = _engine().evaluate_photo(
        facts(tone=Tone.CELEBRATORY, caption="candles before a memorial wall")
    )
    assert any(f.rule_id == "PACK-EXCLUSION:memorial" for f in flagged)


def test_evaluate_photo_does_not_rank() -> None:
    for flag in _engine().evaluate_photo(facts(tone=Tone.SOMBER)):
        assert not hasattr(flag, "score")
        assert not hasattr(flag, "rank")
