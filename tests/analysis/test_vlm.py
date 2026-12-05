"""Adapters behind `VisionProvider`.

`pfs_contracts.conformance` ships no `VisionProviderConformance` (see
`docs/ccr/analysis-vision-and-policy-gaps.md`), so the suite lives here for now and every
provider this section accepts — the contract fake included — runs it. When S1 adds the
suite, this class is replaced by an import.
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from pathlib import Path
from typing import Any

import pytest

from pfs_analysis.schema import ANALYSIS_JSON_SCHEMA
from pfs_analysis.vlm import (
    ANALYSIS_INSTRUCTION,
    CachingVisionProvider,
    LLMVisionProvider,
    PhotoAnalyzer,
    image_data_uri,
)
from pfs_contracts.domain.enums import Tone
from pfs_contracts.fakes import FakeLLMProvider, FakeVisionProvider
from pfs_contracts.protocols import VisionProvider

from .corpus import RAW_CORPUS, fake_vision, write_images


def _image(tmp_path: Path, stem: str = "image53") -> Path:
    p = tmp_path / f"{stem}.jpg"
    p.write_bytes(b"JPEGDATA")
    return p


class VisionProviderContract(ABC):
    """What analysis requires of any vision provider."""

    @abstractmethod
    def make_provider(self) -> VisionProvider: ...

    def test_declares_an_id(self) -> None:
        assert self.make_provider().id

    def test_satisfies_the_protocol(self) -> None:
        assert isinstance(self.make_provider(), VisionProvider)

    def test_analyze_returns_a_mapping(self, tmp_path: Path) -> None:
        out = self.make_provider().analyze(_image(tmp_path), ANALYSIS_JSON_SCHEMA)
        assert isinstance(out, dict)

    def test_analyze_returns_only_schema_keys(self, tmp_path: Path) -> None:
        """The normalizer ignores extras, but a provider inventing fields is a signal the
        schema was not actually enforced."""
        out = self.make_provider().analyze(_image(tmp_path), ANALYSIS_JSON_SCHEMA)
        assert set(out) <= set(ANALYSIS_JSON_SCHEMA["properties"])

    def test_analyze_is_deterministic(self, tmp_path: Path) -> None:
        """Same photo, same answer: Gate A's set must not reshuffle between runs."""
        provider = self.make_provider()
        image = _image(tmp_path)
        assert provider.analyze(image, ANALYSIS_JSON_SCHEMA) == provider.analyze(
            image, ANALYSIS_JSON_SCHEMA
        )

    def test_output_normalizes_without_raising(self, tmp_path: Path) -> None:
        """Whatever the provider says, the result is a usable row. An unmappable tone lands
        as `None` — unclassified, therefore *flagged* at Gate A — rather than raising mid-film.
        ("therefore excluded" until the 2026-08-20 reversal; the normalizer is unchanged.)"""
        analysis = PhotoAnalyzer(self.make_provider()).analyze(_image(tmp_path, "image139"))
        assert analysis.asset_id == "image139"
        assert analysis.tone is None or isinstance(analysis.tone, Tone)


class TestFakeVisionProvider(VisionProviderContract):
    def make_provider(self) -> VisionProvider:
        return FakeVisionProvider(analyses=RAW_CORPUS)


class TestLLMVisionProvider(VisionProviderContract):
    def make_provider(self) -> VisionProvider:
        return LLMVisionProvider(llm=FakeLLMProvider())


class TestCachingVisionProvider(VisionProviderContract):
    def make_provider(self) -> VisionProvider:
        return CachingVisionProvider(inner=FakeVisionProvider(analyses=RAW_CORPUS))


# -- LLMVisionProvider specifics ----------------------------------------------- #


def test_llm_provider_sends_the_schema_and_the_tone_instruction(tmp_path: Path) -> None:
    """An 'assess the photo' prompt with no exclusion vocabulary comes back neutral for a
    memorial ceremony, because nothing in the photo is technically wrong."""
    llm = FakeLLMProvider()
    LLMVisionProvider(llm=llm).analyze(_image(tmp_path), ANALYSIS_JSON_SCHEMA)
    prompt = llm.calls[0]
    assert ANALYSIS_INSTRUCTION in prompt
    for word in ("memorial", "drill", "awareness", "tone_confidence"):
        assert word in prompt


def test_llm_provider_embeds_the_image_as_a_data_uri(tmp_path: Path) -> None:
    llm = FakeLLMProvider()
    image = _image(tmp_path)
    LLMVisionProvider(llm=llm).analyze(image, ANALYSIS_JSON_SCHEMA)
    assert image_data_uri(image) in llm.calls[0]
    assert image_data_uri(image).startswith("data:image/jpeg;base64,")


def test_llm_provider_uses_zero_temperature() -> None:
    """Description is not a creative task, and Gate A must be reproducible."""
    assert LLMVisionProvider(llm=FakeLLMProvider()).temperature == 0.0


def test_llm_provider_refuses_an_oversized_payload(tmp_path: Path) -> None:
    big = tmp_path / "image1.jpg"
    big.write_bytes(b"x" * (2 * 1024 * 1024))
    with pytest.raises(ValueError, match="payload limit"):
        LLMVisionProvider(llm=FakeLLMProvider(), max_payload_mb=1).analyze(
            big, ANALYSIS_JSON_SCHEMA
        )


def test_data_uri_falls_back_for_an_unknown_suffix(tmp_path: Path) -> None:
    odd = tmp_path / "image1.heic"
    odd.write_bytes(b"HEIC")
    assert image_data_uri(odd).startswith("data:application/octet-stream;base64,")


# -- CachingVisionProvider specifics ------------------------------------------ #


def test_caching_provider_calls_through_once_per_image(tmp_path: Path) -> None:
    inner = FakeVisionProvider(analyses=RAW_CORPUS)
    cached = CachingVisionProvider(inner=inner)
    a = _image(tmp_path, "image53")
    b = _image(tmp_path, "image54")
    for _ in range(3):
        cached.analyze(a, ANALYSIS_JSON_SCHEMA)
    cached.analyze(b, ANALYSIS_JSON_SCHEMA)
    assert cached.calls == 2


def test_caching_provider_hands_out_copies(tmp_path: Path) -> None:
    """A caller mutating the returned dict must not poison the cache."""
    cached = CachingVisionProvider(inner=FakeVisionProvider(analyses=RAW_CORPUS))
    image = _image(tmp_path, "image53")
    first: dict[str, Any] = cached.analyze(image, ANALYSIS_JSON_SCHEMA)
    first["tone"] = "somber"
    assert cached.analyze(image, ANALYSIS_JSON_SCHEMA)["tone"] == "celebratory"


def test_caching_provider_derives_its_id_from_the_inner_one() -> None:
    cached = CachingVisionProvider(inner=FakeVisionProvider(id="minimax-vlm"))
    assert cached.id == "cached:minimax-vlm"


def test_caching_provider_separates_distinct_schemas(tmp_path: Path) -> None:
    inner = FakeVisionProvider(analyses=RAW_CORPUS)
    cached = CachingVisionProvider(inner=inner)
    image = _image(tmp_path, "image53")
    cached.analyze(image, ANALYSIS_JSON_SCHEMA)
    cached.analyze(image, {"properties": {"tone": {"type": "string"}}})
    assert cached.calls == 2


# -- PhotoAnalyzer ------------------------------------------------------------- #


def test_analyzer_falls_back_to_the_filename_stem_as_the_asset_id(tmp_path: Path) -> None:
    """Still the behaviour when no id is passed — but only a fallback. See the test below."""
    analysis = PhotoAnalyzer(fake_vision()).analyze(_image(tmp_path, "image122"))
    assert analysis.asset_id == "image122"
    assert analysis.analyzer_id == "fake-vision"


def test_a_passed_asset_id_is_used_verbatim_over_the_filename(tmp_path: Path) -> None:
    """The fix for `docs/ccr/pipeline-integration-findings.md` §1.

    The file here is named the way S2 names an anchor — `{asset_id}_{ratio}.png` — which is why
    the stem was the wrong id: it identified asset `a_1c50`'s analysis as `a_1c50_16x9`, and
    `CurationResult.allowed_ids` inherited that space. Identity is carried now.
    """
    anchor = _image(tmp_path, "a_1c50_16x9")
    analysis = PhotoAnalyzer(fake_vision()).analyze(anchor, asset_id="a_1c50")
    assert analysis.asset_id == "a_1c50"


def test_a_passed_asset_id_reaches_the_placeholder_descriptors(tmp_path: Path) -> None:
    """Not just the row's own id: `schema._coerce_people` stamps the asset id into the
    placeholder descriptors it invents, so a wrong id leaked into what V8 compares."""
    analysis = PhotoAnalyzer(fake_vision()).analyze(
        _image(tmp_path, "image53_16x9"), asset_id="image53"
    )
    for person in analysis.people:
        assert "16x9" not in person.descriptor


def test_analyze_corpus_carries_the_ids_when_given_a_mapping(tmp_path: Path) -> None:
    """The same fix one call up, so `AnalysisStage.run` is not the surviving trap."""
    root = tmp_path / "photos"
    root.mkdir()
    by_id = {}
    for asset_id, stem in (("a_78", "image78_16x9"), ("a_53", "image53_16x9")):
        (root / f"{stem}.png").write_bytes(b"PNG")
        by_id[asset_id] = root / f"{stem}.png"

    out = PhotoAnalyzer(fake_vision()).analyze_corpus(by_id)
    assert [a.asset_id for a in out] == ["a_53", "a_78"]


def test_analyzer_records_its_version() -> None:
    analyzer = PhotoAnalyzer(fake_vision(), analyzer_version="7")
    assert analyzer.analyzer_version == "7"


def test_analyze_corpus_is_ordered_by_asset_id(tmp_path: Path) -> None:
    images = write_images(tmp_path / "photos", ids=("image78", "image53", "image139"))
    out = PhotoAnalyzer(fake_vision()).analyze_corpus(reversed(images))
    assert [a.asset_id for a in out] == ["image139", "image53", "image78"]


def test_analyzer_reports_the_tone_whatever_curation_will_do_with_it(tmp_path: Path) -> None:
    """The analyzer describes; it does not soften. A memorial photo comes back somber whether or
    not any film is configured to exclude it — the detector is unconditional, the decision is
    not."""
    analysis = PhotoAnalyzer(fake_vision()).analyze(_image(tmp_path, "image139"))
    assert analysis.tone is Tone.SOMBER


def test_analyzer_survives_a_provider_returning_junk(tmp_path: Path) -> None:
    """FakeLLMProvider answers every field with the string 'fake-<field>' — numbers
    included. The stage must still produce a usable, honestly-flagged analysis rather than
    crash. (Read "excludable" here before the 2026-08-20 reversal.)"""
    analysis = PhotoAnalyzer(LLMVisionProvider(llm=FakeLLMProvider())).analyze(_image(tmp_path))
    assert analysis.tone is None
    assert analysis.quality_score == 0.0
    assert analysis.people_count == 0
