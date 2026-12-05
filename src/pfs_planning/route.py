"""Route ordering and connective-object selection.

Ordering is not cosmetic — it decides which validation rules the plan has to fight:

  * **V2** demands an occluder whenever the setting changes. Every avoidable setting change
    is an avoidable occluder, and every occluder is a dissolve risk.
  * **V8** demands an identity-safe family whenever two adjacent photos hold entirely
    different people. Those families are only two of eight, so a route that alternates
    strangers burns the V7 variety window on V8 compliance and then has nothing left.

So the route does two things, in this order: group photos by setting so settings change as
few times as possible, then chain within each setting by shared people so an identity change
happens as rarely as possible. Both passes are deterministic; a plan must be diffable across
re-runs, and a route that reshuffles on every invocation makes Gate B approval meaningless.
"""

from __future__ import annotations

from collections.abc import Sequence
from itertools import pairwise

from pfs_contracts.domain import PhotoFacts


def _face_count(photo: PhotoFacts) -> int:
    return len(photo.visible_people)


def _descriptors(photo: PhotoFacts) -> frozenset[str]:
    return frozenset(p.descriptor for p in photo.visible_people)


def group_by_setting(photos: Sequence[PhotoFacts]) -> tuple[tuple[PhotoFacts, ...], ...]:
    """One group per setting, groups in order of first appearance.

    First-appearance order rather than alphabetical: the curated input arrives in the order
    S3 selected it, which already carries the human's sense of the film's arc. Reordering
    settings alphabetically would throw that away for nothing.
    """
    groups: dict[str, list[PhotoFacts]] = {}
    for photo in photos:
        groups.setdefault(photo.setting, []).append(photo)
    return tuple(tuple(v) for v in groups.values())


def chain_by_people(
    photos: Sequence[PhotoFacts], *, start: PhotoFacts | None = None
) -> tuple[PhotoFacts, ...]:
    """Greedy nearest-neighbour on shared visible people.

    Starts from the photo with the most visible faces — people are the subject, so the
    strongest photo leads — and repeatedly takes the remaining photo sharing the most people
    with the current one. Ties break on descriptor count, then `photo_id`, so the result is
    total-ordered and reproducible.

    `start` overrides the opening photo. Used by `order_setting_groups` to make a group *begin*
    with whichever of its photos shares the most people with the previous group's last photo:
    a group's internal chain is worthless if its seam to the group before it is a stranger cut.
    """
    remaining = list(photos)
    if not remaining:
        return ()

    remaining.sort(key=lambda p: (-_face_count(p), p.photo_id))
    if start is not None:
        for i, p in enumerate(remaining):
            if p.photo_id == start.photo_id:
                remaining.insert(0, remaining.pop(i))
                break
    ordered = [remaining.pop(0)]

    while remaining:
        current = _descriptors(ordered[-1])
        remaining.sort(
            key=lambda p: (-len(current & _descriptors(p)), -_face_count(p), p.photo_id)
        )
        ordered.append(remaining.pop(0))

    return tuple(ordered)


def _entry_photo(
    tail: frozenset[str], group: Sequence[PhotoFacts]
) -> PhotoFacts:
    """The photo of `group` sharing the most people with `tail`. `photo_id` breaks ties."""
    return max(group, key=lambda p: (len(tail & _descriptors(p)), p.photo_id))


def _seam_rank(
    tail: frozenset[str], group: Sequence[PhotoFacts], index: int
) -> tuple[int, int, int, str]:
    """Sort key: best overlap first, then most faces, then original order, then id."""
    best = _entry_photo(tail, group)
    return (-len(tail & _descriptors(best)), -_face_count(best), index, best.photo_id)


def order_setting_groups(
    groups: Sequence[Sequence[PhotoFacts]],
) -> tuple[tuple[PhotoFacts, ...], ...]:
    """Order the setting groups so their **seams** share people, and chain each from its seam.

    `chain_by_people` makes the inside of a group good and says nothing about the joins between
    groups, which were left in first-appearance order. Those joins are where identity changes
    concentrated — and an identity change is the expensive kind: it cuts the eight device families
    down to two, so a route whose every group boundary is a stranger cut spends its whole variety
    budget on V8 compliance and then has nothing left. That is what made a route of one photo per
    setting unplannable at all
    (`docs/ccr/planning-identity-change-routes-are-unplannable.md`).

    The first group keeps its place. First-appearance order carries the human's sense of the
    film's arc, and the opener is the one photo a user may have pinned, so it is not the greedy
    pass's to reorder. Everything after it is chosen greedily: whichever remaining group holds the
    photo sharing the most people with the current tail, entered *at* that photo.

    Ties break on the group's original index then `photo_id`, so the route is reproducible — a
    plan that reshuffles between runs makes Gate B approval meaningless.
    """
    pending = [(i, tuple(g)) for i, g in enumerate(groups) if g]
    if not pending:
        return ()

    ordered: list[tuple[PhotoFacts, ...]] = [chain_by_people(pending.pop(0)[1])]

    while pending:
        tail = _descriptors(ordered[-1][-1])
        pending.sort(key=lambda entry: _seam_rank(tail, entry[1], entry[0]))
        group = pending.pop(0)[1]
        ordered.append(chain_by_people(group, start=_entry_photo(tail, group)))

    return tuple(ordered)


def order_photos(
    photos: Sequence[PhotoFacts], *, opener_photo_id: str | None = None
) -> tuple[PhotoFacts, ...]:
    """The film's photo order.

    `opener_photo_id` pins the first photo — a user choice at Gate B, honoured by promoting
    that photo's whole setting group to the front and that photo to the front of its group,
    rather than by lifting it out of its group and immediately manufacturing a setting change.
    """
    raw = [list(g) for g in group_by_setting(photos)]

    if opener_photo_id is not None:
        for i, group in enumerate(raw):
            ids = [p.photo_id for p in group]
            if opener_photo_id in ids:
                pinned = group[ids.index(opener_photo_id)]
                raw[i] = [pinned, *(p for p in group if p.photo_id != opener_photo_id)]
                raw.insert(0, raw.pop(i))
                break

    groups = list(order_setting_groups(raw))

    # The pin survives the greedy pass: `order_setting_groups` leaves the first group in place,
    # but `chain_by_people` picks that group's own opener by face count, which would unpin it.
    if opener_photo_id is not None and groups:
        head = groups[0]
        if any(p.photo_id == opener_photo_id for p in head):
            groups[0] = chain_by_people(
                head, start=next(p for p in head if p.photo_id == opener_photo_id)
            )

    return tuple(photo for group in groups for photo in group)


def setting_changes(photos: Sequence[PhotoFacts]) -> int:
    return sum(1 for a, b in pairwise(photos) if a.setting != b.setting)


def identity_changes(photos: Sequence[PhotoFacts]) -> int:
    """Adjacent pairs V8 will treat as an identity change.

    Mirrors `rules._v8`: a pair is exempt when either photo shows nobody, or when the two
    sets of descriptors overlap at all.
    """
    count = 0
    for a, b in pairwise(photos):
        da, db = _descriptors(a), _descriptors(b)
        if da and db and not (da & db):
            count += 1
    return count


def is_identity_change(from_facts: PhotoFacts, to_facts: PhotoFacts) -> bool:
    da, db = _descriptors(from_facts), _descriptors(to_facts)
    return bool(da) and bool(db) and not (da & db)


def pick_connective_object(
    photos: Sequence[PhotoFacts], *, min_appearances: int = 2
) -> str | None:
    """The object that recurs through the film, or None.

    `route.connective_object` exists in the data model (docs/03) because a device motivated
    by something the audience has already seen reads as intent; the same device motivated by
    a new object every time reads as a bag of tricks. Counted over photos, not occurrences,
    so one photo listing "milk carton" three times does not win.

    The returned string is a verbatim analysis description — the planner selects, it does not
    describe.
    """
    counts: dict[str, int] = {}
    for photo in photos:
        for obj in dict.fromkeys(photo.objects):
            counts[obj] = counts.get(obj, 0) + 1

    best = [(o, c) for o, c in counts.items() if c >= min_appearances]
    if not best:
        return None
    best.sort(key=lambda item: (-item[1], item[0]))
    return best[0][0]
