"""Stages ② and ③ wired together — the shape the orchestrator calls."""

from __future__ import annotations

from pathlib import Path

from pfs_analysis.curation import CurationConfig
from pfs_analysis.pipeline import AnalysisStage
from pfs_analysis.schema import Tone
from pfs_contracts.domain.values import PhotoFacts

from .corpus import (
    EXCLUSION_LIST,
    USABLE_IDS,
    celebration_config,
    fake_vision,
    keyword_policy,
    write_images,
)


def _stage(**kwargs: object) -> AnalysisStage:
    """A celebration film by default, since that is what the corpus is. `config` is what says
    so — the stage itself imposes nothing."""
    kwargs.setdefault("config", celebration_config())
    return AnalysisStage(  # type: ignore[arg-type]
        vision=fake_vision(), policy=keyword_policy(), **kwargs
    )


def test_run_returns_all_three_layers(tmp_path: Path) -> None:
    images = write_images(tmp_path / "media")
    result = _stage().run(images, runtime_s=63)
    assert len(result.analyses) == len(images)
    assert result.curation.allowed
    assert result.selection.photo_ids


def test_curation_runs_before_selection(tmp_path: Path) -> None:
    """Order is the safety property: a photo this film's pack excluded cannot be ranked into it,
    because it was never in the ranking pool. `USABLE_IDS` rather than `ALLOWED_RAW` since the
    reversal — the pool gained the flagged-but-kept photo."""
    images = write_images(tmp_path / "media")
    result = _stage().run(images, runtime_s=400)
    assert set(result.selection.photo_ids) <= USABLE_IDS
    assert not set(result.selection.photo_ids) & EXCLUSION_LIST


def test_photo_facts_are_contract_types(tmp_path: Path) -> None:
    images = write_images(tmp_path / "media")
    result = _stage().run(images, runtime_s=21)
    assert all(isinstance(f, PhotoFacts) for f in result.photo_facts)


def test_a_narrower_config_flows_through(tmp_path: Path) -> None:
    """**Used to pass `allowed_tones=frozenset({Tone.CELEBRATORY})`**, an allowlist whose default
    was `{CELEBRATORY, NEUTRAL}` and which a validator refused to widen. It is a denylist now, so
    the same film is expressed by naming the tone to leave out — and the default denies nothing.
    """
    images = write_images(tmp_path / "media")
    strict = CurationConfig(
        excluding_tones=frozenset({Tone.NEUTRAL, *celebration_config().excluding_tones})
    )
    kept = {a.asset_id for a in _stage(config=strict).run(images, runtime_s=140).curation.allowed}
    assert "image37" not in kept  # neutral tone, kept by default and not by this config

    default = _stage(config=CurationConfig()).run(images, runtime_s=140)
    assert "image37" in {a.asset_id for a in default.curation.allowed}


def test_run_on_skips_the_vision_provider_entirely(tmp_path: Path) -> None:
    images = write_images(tmp_path / "media")
    stage = _stage()
    analysed = stage.run(images, runtime_s=63)
    reused = stage.run_on(analysed.analyses, runtime_s=63)
    assert reused.selection == analysed.selection


def test_a_custom_pace_flows_through(tmp_path: Path) -> None:
    images = write_images(tmp_path / "media")
    result = _stage().run(images, runtime_s=60, seconds_per_photo=30)
    assert len(result.selection.photo_ids) == 2
