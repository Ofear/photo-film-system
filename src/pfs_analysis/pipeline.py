"""Stages ② and ③ as one call, which is what the orchestrator actually invokes.

Kept separate from the parts so each part stays testable on its own, and so the order is
stated in one place: analyze → curate → select. Selection never runs before curation, which is
what makes a photo the tenant's pack excluded unrankable rather than merely unlikely.

`config` defaults to a bare `CurationConfig()`, which excludes nothing on tone. A tenant that
wants the celebration-film gate passes `CurationConfig.for_pack(pack)` — the same object the
`PolicyEngine` was built from, so the film's two layers cannot disagree about which film this is.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from pathlib import Path

from pfs_contracts.domain.values import PhotoFacts
from pfs_contracts.protocols import PolicyEngine, VisionProvider

from .curation import CurationConfig, CurationResult, curate
from .schema import PhotoAnalysis
from .selection import SECONDS_PER_PHOTO, Selection, select
from .vlm import PhotoAnalyzer


@dataclass(frozen=True)
class AnalysisResult:
    """Everything Gate A needs to render, and everything S4 needs to plan."""

    analyses: tuple[PhotoAnalysis, ...]
    curation: CurationResult
    selection: Selection

    @property
    def photo_facts(self) -> tuple[PhotoFacts, ...]:
        """`PhotoFacts` for the selected photos, in pick order — the shape V1-V9 consume."""
        by_id = {a.asset_id: a for a in self.analyses}
        return tuple(by_id[pid].to_photo_facts() for pid in self.selection.photo_ids)


@dataclass(frozen=True)
class AnalysisStage:
    vision: VisionProvider
    policy: PolicyEngine
    config: CurationConfig = field(default_factory=CurationConfig)

    def run(
        self,
        images: Iterable[Path] | Mapping[str, Path],
        runtime_s: float,
        *,
        seconds_per_photo: float = SECONDS_PER_PHOTO,
    ) -> AnalysisResult:
        """`images` may be a `{asset_id: image}` mapping, which is the form that carries identity
        rather than re-deriving it from a filename — see `PhotoAnalyzer.analyze`."""
        analyses = PhotoAnalyzer(self.vision).analyze_corpus(images)
        return self.run_on(analyses, runtime_s, seconds_per_photo=seconds_per_photo)

    def run_on(
        self,
        analyses: tuple[PhotoAnalysis, ...],
        runtime_s: float,
        *,
        seconds_per_photo: float = SECONDS_PER_PHOTO,
    ) -> AnalysisResult:
        """Re-curate and re-select without paying for the VLM again — what a runtime change
        at Gate A does, and the reason analyses are stored per analyzer_version."""
        curation = curate(analyses, self.policy, self.config)
        selection = select(curation, runtime_s, seconds_per_photo=seconds_per_photo)
        return AnalysisResult(analyses=analyses, curation=curation, selection=selection)
