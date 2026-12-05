"""The ingest pipeline: raw bytes in, verified anchors out.

Order is load-bearing. Orientation is corrected before the perceptual hash (or a sideways
copy reads as a different picture), dedupe runs before the anchor pass (or we pay to crop and
verify the same photo three times), and verification runs on what came *back* out of storage.

Nothing here rejects a photo on grounds of content. Tone and policy exclusions are S3's and
S11's, and Gate A is a human step (`CLAUDE.md` §8) — ingest's job is to hand that reviewer a
clean, complete, honestly-annotated set.
"""

from __future__ import annotations

from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field

from pfs_contracts.domain.enums import Severity

from .anchors import AnchorBuilder
from .dedupe import DEFAULT_THRESHOLD, dedupe
from .errors import IngestError
from .features import FeatureSource, StaticFeatureSource
from .keys import KeySpace
from .models import (
    ANCHOR_16X9,
    Anchor,
    AnchorFormat,
    IngestReport,
    NormalizedAsset,
    Problem,
    RawAsset,
)
from .normalize import NormalizeConfig, Normalized, encode_png, extension_for, normalize
from .sources.upload import UploadSource


@dataclass
class IngestPipeline:
    """Wires storage, a feature source and the anchor builder for one project."""

    storage: object  # pfs_contracts.protocols.Storage — consumed structurally
    keys: KeySpace
    features: FeatureSource = field(default_factory=StaticFeatureSource)
    fmt: AnchorFormat = ANCHOR_16X9
    config: NormalizeConfig = field(default_factory=NormalizeConfig)
    dedupe_threshold: int = DEFAULT_THRESHOLD
    store_normalized: bool = True
    #: Built from the fields above, and exposed: the generation worker resolving a chain frame
    #: needs the builder on its own, without re-running intake.
    anchors: AnchorBuilder = field(init=False)

    def __post_init__(self) -> None:
        self.anchors = AnchorBuilder(storage=self.storage, keys=self.keys, fmt=self.fmt)

    def ingest(self, raws: Iterable[RawAsset]) -> IngestReport:
        """Normalize, store, dedupe, then anchor one representative per duplicate group."""
        normalized: list[Normalized] = []
        rejected: list[tuple[str, str]] = []
        problems: list[Problem] = []

        for raw in raws:
            try:
                normalized.append(self._store(normalize(raw, config=self.config)))
            except IngestError as exc:
                rejected.append((raw.filename, str(exc)))

        report = dedupe([n.asset for n in normalized], threshold=self.dedupe_threshold)
        representatives = set(report.unique_ids)
        anchors: list[Anchor] = []
        for item in normalized:
            if item.asset.asset_id not in representatives:
                continue
            anchor = self.anchors.build(item, self.features.features(item))
            anchors.append(anchor)
            problems.extend(_annotate(anchor))

        if duplicates := report.duplicate_ids:
            problems.append(
                Problem(
                    code="DUPLICATES_COLLAPSED",
                    severity=Severity.COSMETIC,
                    message=(
                        f"{len(duplicates)} near-duplicate(s) collapsed: "
                        f"{', '.join(duplicates)}"
                    ),
                )
            )

        return IngestReport(
            assets=tuple(n.asset for n in normalized),
            dedupe=report,
            anchors=tuple(anchors),
            rejected=tuple(rejected),
            problems=tuple(problems),
        )

    def ingest_uploads(self, items: Sequence[tuple[str, bytes]]) -> IngestReport:
        """Convenience entry point for a folder drop: accept, then ingest.

        Files the upload source refused (not an image, too large) are folded into the same
        `rejected` list as decode failures, so one report explains the whole drop.
        """
        source = UploadSource(config=self.config)
        raws = list(source.accept_many(items))
        report = self.ingest(raws)
        return report.model_copy(update={"rejected": tuple(source.skipped) + report.rejected})

    def _store(self, item: Normalized) -> Normalized:
        asset = item.asset
        original_key = self.keys.original(asset.sha256, extension_for(item.image, asset.filename))
        normalized_key = self.keys.normalized(asset.asset_id)
        # Content-addressed: the same photo dropped twice writes once (docs/03 §2).
        if not self.storage.exists(original_key):  # type: ignore[attr-defined]
            self.storage.put(original_key, item.raw_data or encode_png(item.image))  # type: ignore[attr-defined]
        if self.store_normalized:
            self.storage.put(normalized_key, encode_png(item.image))  # type: ignore[attr-defined]
        updated: NormalizedAsset = asset.model_copy(
            update={"original_key": original_key, "normalized_key": normalized_key}
        )
        # raw_data deliberately dropped: it is in storage now, and holding it would double
        # the memory cost of a large drop for nothing.
        return Normalized(asset=updated, image=item.image)


def _annotate(anchor: Anchor) -> list[Problem]:
    """Lift an anchor's own verification problems into the run-level report, tagged with the
    asset they belong to. The verification object keeps the untagged originals."""
    if anchor.verification is None:  # pragma: no cover - build() always verifies
        return []
    return [
        p.model_copy(update={"message": f"{anchor.asset_id}: {p.message}"})
        for p in anchor.verification.problems
    ]
