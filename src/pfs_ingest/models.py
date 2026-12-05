"""Ingest value objects.

The asset, anchor and geometry vocabulary now lives in the CONTRACT
(`pfs_contracts.domain.assets`) -- S2's CCR `ingest-asset-and-anchor-types.md` was accepted and
the types were promoted unchanged, so this is a move rather than a redesign. They are re-exported
below so every existing `from pfs_ingest.models import Box` keeps working.

What remains defined here is genuinely ingest-local: `RawAsset` holds upload bytes, and the
dedupe/report shapes describe one ingest RUN rather than naming something other sections pass
around. Promoting those would have put one section's process vocabulary in a shared file.
"""

from __future__ import annotations

from pydantic import ConfigDict, Field

from pfs_contracts.domain.assets import (
    ANCHOR_16X9,
    Anchor,
    AnchorFeature,
    AnchorFormat,
    AnchorVerification,
    Box,
    CropPlan,
    FeatureKind,
    NormalizedAsset,
    Problem,
)
from pfs_contracts.domain.values import Frozen

__all__ = [
    "ANCHOR_16X9",
    "Anchor",
    "AnchorFeature",
    "AnchorFormat",
    "AnchorVerification",
    "Box",
    "CropPlan",
    "DedupeReport",
    "DuplicateGroup",
    "FeatureKind",
    "Frozen",
    "IngestReport",
    "NormalizedAsset",
    "Problem",
    "RawAsset",
]


class RawAsset(Frozen):
    """An accepted upload, before decode. Content-addressed by sha256 (`docs/03 §2`).

    Stays local: it carries the raw bytes, which no other section ever holds.
    """

    filename: str
    sha256: str
    data: bytes
    source: str = "upload"  # "upload" | "drive:<file_id>"

    model_config = ConfigDict(frozen=True, extra="forbid")


class DuplicateGroup(Frozen):
    """One representative plus the assets that duplicate it."""

    representative: str
    duplicates: tuple[str, ...] = ()
    exact: tuple[str, ...] = ()  # byte-identical (sha256) members of `duplicates`

    @property
    def size(self) -> int:
        return 1 + len(self.duplicates)


class DedupeReport(Frozen):
    groups: tuple[DuplicateGroup, ...] = ()
    threshold: int = 8

    @property
    def unique_ids(self) -> tuple[str, ...]:
        return tuple(g.representative for g in self.groups)

    @property
    def duplicate_ids(self) -> tuple[str, ...]:
        return tuple(d for g in self.groups for d in g.duplicates)


class IngestReport(Frozen):
    """What one ingest run produced. Deliberately survey-shaped: a whole drop is inspected
    before anything is escalated, because Gate A is a human review step (`CLAUDE.md` §8).

    **`assets` and `anchors` are NOT 1:1, and the difference is `dedupe.duplicate_ids`.**
    `assets` is every ACCEPTED upload; `anchors` is one per DEDUPE REPRESENTATIVE. Measured on
    the pipeline's own fixture: 12 assets, 8 anchors, and the four un-anchored ids were exactly
    the dedupe duplicates. A consumer that iterates `assets` to analyse photos therefore pays
    for a VLM call per redundant photo and then hands the planner the same photo twice — no
    error, just a costlier film with a repeated shot. **Iterate `representatives` (or
    `anchor_by_asset`) whenever one item of work per PHOTO is what you mean**; iterate `assets`
    only when you mean every upload, such as reporting what the drop contained at Gate A.
    Filed as `docs/ccr/pipeline-integration-findings.md` §3.
    """

    assets: tuple[NormalizedAsset, ...] = ()
    dedupe: DedupeReport = DedupeReport()
    anchors: tuple[Anchor, ...] = ()
    rejected: tuple[tuple[str, str], ...] = ()  # (filename, reason)
    problems: tuple[Problem, ...] = Field(default_factory=tuple)

    @property
    def failed_anchors(self) -> tuple[Anchor, ...]:
        return tuple(a for a in self.anchors if not a.ok)

    @property
    def anchor_by_asset(self) -> dict[str, Anchor]:
        """`asset_id -> anchor`, for the assets that have one."""
        return {a.asset_id: a for a in self.anchors}

    @property
    def representatives(self) -> tuple[NormalizedAsset, ...]:
        """The assets that HAVE an anchor, in `assets` order — one per distinct photo.

        Defined by the anchors actually produced rather than by subtracting
        `dedupe.duplicate_ids`, so it stays true if a representative's anchor fails to be
        produced at all. It is the correct thing to iterate for any per-photo work downstream:
        analysis, planning, generation.
        """
        anchored = self.anchor_by_asset
        return tuple(a for a in self.assets if a.asset_id in anchored)

    @property
    def unanchored_ids(self) -> tuple[str, ...]:
        """Accepted assets with no anchor — the complement of `representatives`. Expected to be
        the dedupe duplicates; anything else in here is a `problems` entry worth reading."""
        anchored = self.anchor_by_asset
        return tuple(a.asset_id for a in self.assets if a.asset_id not in anchored)
