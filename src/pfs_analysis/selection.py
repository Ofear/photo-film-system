"""Choosing the photos the film is actually built from — roughly one per 7 seconds.

Coverage before depth. The picker takes each cluster's best photo before any cluster gets a
second one, so a film that needs 20 photos out of 40 clusters shows 20 different moments
rather than the four best angles on five of them. Only when clusters run out does it come
back for seconds.

Reproducibility is a requirement, not a nicety: Gate A's quote and the whole plan hang off
this set, and a set that reshuffles between runs makes every downstream comparison
meaningless. So there is no randomness, no clock and no dependence on input order — every
ordering ends in an asset-id tiebreak.

An excluded photo can never be selected. `select()` takes the `CurationResult`, reads only
`allowed`, and raises if a caller hands it an analysis that curation excluded.

**Selection still ranks and picks, and that is the product's job** — a 2:47 film out of 148
photos is only possible because something chooses. What it must never do is dress "not
selected" up as "not allowed": a photo left out here is a photo that lost a ranking, and the
user can pin it (`CurationConfig.always_include`), lengthen the film, or re-run. Nothing in
this module refuses anything.
"""

from __future__ import annotations

import math
from dataclasses import dataclass

from .clustering import Cluster, cluster
from .curation import CurationResult
from .ranking import photo_score
from .schema import PhotoAnalysis

#: One photo per this many seconds of runtime. The reference film ran ~140s over 23 photos,
#: i.e. ~6s each; 7s is that measurement rounded toward fewer, longer clips, which is the
#: safer direction — H3's duration range is 4-15s and a 4s clip has less room for the
#: named-action phases that keep a landing from freezing.
SECONDS_PER_PHOTO = 7.0


def target_count(runtime_s: float, seconds_per_photo: float = SECONDS_PER_PHOTO) -> int:
    """How many photos a film of this length wants. At least 1; never fractional."""
    if runtime_s <= 0:
        raise ValueError("runtime_s must be > 0")
    if seconds_per_photo <= 0:
        raise ValueError("seconds_per_photo must be > 0")
    # floor(x + 0.5) rather than round(), which rounds half to even: round(2.5) == 2 would
    # make a 17.5s film want two photos and an 24.5s one want four.
    return max(1, math.floor(runtime_s / seconds_per_photo + 0.5))


@dataclass(frozen=True)
class SelectionNote:
    """Why this photo is in the film, at Gate A resolution."""

    asset_id: str
    cluster_key: str
    score: float
    pass_index: int  # 0 = first photo from its cluster, 1 = second, ...
    reason: str


@dataclass(frozen=True)
class Selection:
    """The curated set. `photo_ids` is in pick order — coverage order, not film order;
    sequencing the film is the planner's job (S4)."""

    photo_ids: tuple[str, ...]
    notes: tuple[SelectionNote, ...]
    clusters: tuple[Cluster, ...]
    target: int
    requested_runtime_s: float

    @property
    def clusters_covered(self) -> frozenset[str]:
        return frozenset(n.cluster_key for n in self.notes)

    @property
    def has_near_duplicates(self) -> bool:
        """True once any cluster contributed twice — i.e. clusters ran out before the target
        did. Legitimate, but Gate A should say so rather than hide it."""
        return len(self.clusters_covered) < len(self.photo_ids)

    def analyses(self, curation: CurationResult) -> tuple[PhotoAnalysis, ...]:
        by_id = {a.asset_id: a for a in curation.allowed}
        return tuple(by_id[pid] for pid in self.photo_ids)


def select(
    curation: CurationResult,
    runtime_s: float,
    *,
    seconds_per_photo: float = SECONDS_PER_PHOTO,
    threshold: float | None = None,
) -> Selection:
    """Pick ~`runtime_s / seconds_per_photo` photos, covering distinct clusters first."""
    target = target_count(runtime_s, seconds_per_photo)
    allowed = curation.allowed
    if not allowed:
        return Selection(
            photo_ids=(), notes=(), clusters=(), target=target, requested_runtime_s=runtime_s
        )

    excluded_ids = set(curation.excluded_ids)
    leaked = sorted(a.asset_id for a in allowed if a.asset_id in excluded_ids)
    if leaked:
        # Belt and braces: an excluded photo reaching selection is an incident, so fail loud
        # rather than rank it.
        raise ValueError(f"excluded photos reached selection: {leaked}")

    clusters = (
        cluster(allowed) if threshold is None else cluster(allowed, threshold=threshold)
    )
    scores = {a.asset_id: photo_score(a) for a in allowed}

    # Each cluster's members, best first. Ties break on asset id.
    ranked_members: dict[str, list[str]] = {
        c.key: sorted(c.members, key=lambda pid: (-scores[pid], pid)) for c in clusters
    }
    # Clusters themselves, best-first by their best photo — so if the target is smaller than
    # the number of clusters, the moments that get in are the strongest ones.
    cluster_order = sorted(clusters, key=lambda c: (-scores[ranked_members[c.key][0]], c.key))

    picked: list[SelectionNote] = []
    pass_index = 0
    while len(picked) < target:
        progressed = False
        for c in cluster_order:
            if len(picked) >= target:
                break
            members = ranked_members[c.key]
            if pass_index >= len(members):
                continue
            pid = members[pass_index]
            picked.append(
                SelectionNote(
                    asset_id=pid,
                    cluster_key=c.key,
                    score=scores[pid],
                    pass_index=pass_index,
                    reason=(
                        f"best of cluster {c.key!r} ({len(members)} near-duplicate"
                        f"{'s' if len(members) != 1 else ''}), score {scores[pid]:.3f}"
                        if pass_index == 0
                        else (
                            f"cluster {c.key!r} again (pass {pass_index + 1}): more photos "
                            f"needed than distinct moments available, score {scores[pid]:.3f}"
                        )
                    ),
                )
            )
            progressed = True
        if not progressed:
            break  # every cluster exhausted: fewer usable photos than the runtime wants
        pass_index += 1

    return Selection(
        photo_ids=tuple(n.asset_id for n in picked),
        notes=tuple(picked),
        clusters=clusters,
        target=target,
        requested_runtime_s=runtime_s,
    )
