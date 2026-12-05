"""Near-duplicate detection.

The reference drop was unzipped out of a `.pptx`, which is exactly the intake that produces
the same picture three times at three sizes. Byte identity finds none of those, so grouping
is on the perceptual hash with an explicit bit threshold.

Threshold: 8 bits of 64. Measured on the fixture anchors — a re-encode plus a brightness
shift plus a resize stays in the low single digits, while two genuinely different photos
from the same shoot sit far above it. The number is a knob, not a constant, because a drop
of near-identical burst frames wants a tighter one.
"""

from __future__ import annotations

from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field

from .fingerprint import hamming
from .models import DedupeReport, DuplicateGroup, NormalizedAsset

#: Default bit distance at or below which two photos are the same picture.
DEFAULT_THRESHOLD = 8


@dataclass
class _Group:
    representative: NormalizedAsset
    duplicates: list[NormalizedAsset] = field(default_factory=list)
    exact: list[str] = field(default_factory=list)


@dataclass
class Deduper:
    """Greedy single-pass grouper.

    First asset seen wins the group, which makes the representative predictable from the
    caller's order (usually filename order) rather than from a hash. Deterministic for a
    given input order, which is all the fakes' determinism rule requires.
    """

    threshold: int = DEFAULT_THRESHOLD
    _groups: list[_Group] = field(default_factory=list)
    _by_sha: dict[str, _Group] = field(default_factory=dict)

    def add(self, asset: NormalizedAsset) -> DuplicateGroup:
        """File one asset. Returns the group it landed in, as it now stands."""
        exact = self._by_sha.get(asset.sha256)
        if exact is not None:
            exact.duplicates.append(asset)
            exact.exact.append(asset.asset_id)
            return _freeze(exact)

        for group in self._groups:
            if hamming(group.representative.phash, asset.phash) <= self.threshold:
                group.duplicates.append(asset)
                self._by_sha.setdefault(asset.sha256, group)
                return _freeze(group)

        group = _Group(representative=asset)
        self._groups.append(group)
        self._by_sha[asset.sha256] = group
        return _freeze(group)

    def extend(self, assets: Iterable[NormalizedAsset]) -> None:
        for asset in assets:
            self.add(asset)

    def report(self) -> DedupeReport:
        return DedupeReport(
            groups=tuple(_freeze(g) for g in self._groups),
            threshold=self.threshold,
        )

    def distance(self, a: NormalizedAsset, b: NormalizedAsset) -> int:
        """Bit distance between two assets. Exposed because a Gate A reviewer overriding a
        dedupe decision needs the number, not just the verdict."""
        return hamming(a.phash, b.phash)


def _freeze(group: _Group) -> DuplicateGroup:
    return DuplicateGroup(
        representative=group.representative.asset_id,
        duplicates=tuple(d.asset_id for d in group.duplicates),
        exact=tuple(group.exact),
    )


def dedupe(
    assets: Sequence[NormalizedAsset], *, threshold: int = DEFAULT_THRESHOLD
) -> DedupeReport:
    """Group a whole drop in one call."""
    deduper = Deduper(threshold=threshold)
    deduper.extend(assets)
    return deduper.report()
