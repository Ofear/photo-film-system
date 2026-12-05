"""Route ordering and connective-object selection."""

from __future__ import annotations

from pfs_planning.route import (
    chain_by_people,
    group_by_setting,
    identity_changes,
    is_identity_change,
    order_photos,
    pick_connective_object,
    setting_changes,
)

from .conftest import photo


def test_photos_are_grouped_by_setting_in_first_appearance_order() -> None:
    """First appearance, not alphabetical: the curated input already carries the human's
    sense of the film's arc."""
    photos = [
        photo("a", "restaurant"),
        photo("b", "office"),
        photo("c", "restaurant"),
        photo("d", "office"),
    ]
    groups = group_by_setting(photos)
    assert [g[0].setting for g in groups] == ["restaurant", "office"]
    assert [p.photo_id for p in groups[0]] == ["a", "c"]


def test_ordering_minimises_setting_changes() -> None:
    """Every avoidable setting change is an avoidable occluder (V2), and every occluder is a
    dissolve risk."""
    photos = [
        photo("a", "restaurant"),
        photo("b", "office"),
        photo("c", "restaurant"),
        photo("d", "office"),
        photo("e", "restaurant"),
    ]
    assert setting_changes(photos) == 4
    assert setting_changes(order_photos(photos)) == 1


def test_ordering_minimises_identity_changes_within_a_setting() -> None:
    """V8 allows only two of eight families for an identity change, so a route that
    alternates strangers spends its whole variety window on V8 compliance."""
    photos = [
        photo("a", "office", people=("man with beard",)),
        photo("b", "office", people=("woman in blue apron",)),
        photo("c", "office", people=("man with beard",)),
        photo("d", "office", people=("woman in blue apron",)),
    ]
    assert identity_changes(photos) == 3
    assert identity_changes(order_photos(photos)) == 1


def test_setting_groups_are_ordered_so_their_seams_share_people() -> None:
    """The join *between* two setting groups is where identity changes concentrated.

    `chain_by_people` only ever made the inside of a group good; group order was
    first-appearance, so an unlucky input put two groups of strangers next to each other while a
    group sharing people sat further down the list. An identity change is the expensive kind — it
    cuts eight device families to two — so removing one is worth a reorder.

    Measured on this input: 2 identity changes before, 1 after.
    """
    photos = [
        photo("a1", "office", people=("ana", "ben")),
        photo("b1", "canteen", people=("xx", "yy")),
        photo("c1", "warehouse", people=("ben", "cara")),
    ]
    ordered = order_photos(photos)
    assert [p.photo_id for p in ordered] == ["a1", "c1", "b1"]
    assert identity_changes(ordered) == 1
    # Still one group per setting — the seam pass reorders groups, it does not interleave them.
    assert setting_changes(ordered) == 2


def test_the_seam_pass_cannot_rescue_a_corpus_with_no_shared_people() -> None:
    """The residual limit, stated rather than implied fixed.

    One photo per setting and a different person in each: there is no seam to find, so every join
    is an identity change and the route is exactly as hard as before. This is the corpus that made
    planning impossible at all, and the answer to it is not ordering — it is the user choosing
    transitions in the storyboard editor (`AC-M2-17`, `AC-M2-19`).
    """
    photos = [photo(f"s{i}", f"room{i}", people=(f"stranger {i}",)) for i in range(6)]
    ordered = order_photos(photos)
    assert identity_changes(ordered) == 5
    assert len(ordered) == 6, "no photo may be dropped to make the numbers look better"


def test_the_photo_with_the_most_faces_leads_its_group() -> None:
    """People are the subject, so the strongest photo opens."""
    photos = [
        photo("a", "office", people=("man with beard",)),
        photo("b", "office", people=("man with beard", "woman in blue apron", "third")),
    ]
    assert chain_by_people(photos)[0].photo_id == "b"


def test_ordering_is_deterministic() -> None:
    """A route that reshuffles on every invocation makes Gate B approval meaningless."""
    photos = [
        photo("a", "office", people=("x",)),
        photo("b", "restaurant", people=("y",)),
        photo("c", "office", people=("x", "y")),
        photo("d", "restaurant", people=("z",)),
    ]
    first = [p.photo_id for p in order_photos(photos)]
    for _ in range(5):
        assert [p.photo_id for p in order_photos(photos)] == first


def test_an_opener_is_pinned_without_manufacturing_a_setting_change() -> None:
    photos = [
        photo("a", "restaurant", people=("x",)),
        photo("b", "restaurant", people=("x",)),
        photo("c", "office", people=("y", "z")),
        photo("d", "office", people=("y",)),
    ]
    ordered = order_photos(photos, opener_photo_id="d")
    assert ordered[0].photo_id == "d"
    # d's whole setting group came with it, so the film still changes setting only once.
    assert setting_changes(ordered) == 1


def test_pinning_an_unknown_opener_is_ignored() -> None:
    photos = [photo("a", "office"), photo("b", "office")]
    assert [p.photo_id for p in order_photos(photos, opener_photo_id="zzz")] == ["a", "b"]


def test_empty_input_orders_to_nothing() -> None:
    assert order_photos([]) == ()
    assert chain_by_people([]) == ()
    assert group_by_setting([]) == ()


# --- identity change detection mirrors rules._v8 ------------------------- #


def test_identity_change_needs_two_non_overlapping_crowds() -> None:
    a = photo("a", "office", people=("man with beard",))
    b = photo("b", "office", people=("woman in blue apron",))
    assert is_identity_change(a, b)


def test_overlapping_people_are_not_an_identity_change() -> None:
    a = photo("a", "office", people=("man with beard", "woman in blue apron"))
    b = photo("b", "office", people=("man with beard",))
    assert not is_identity_change(a, b)


def test_an_empty_photo_is_exempt() -> None:
    a = photo("a", "office", people=("man with beard",))
    assert not is_identity_change(a, photo("b", "office"))
    assert not is_identity_change(photo("b", "office"), a)


def test_a_face_that_is_not_visible_does_not_count_as_identity() -> None:
    from pfs_contracts.domain import PersonFacts, PhotoFacts

    hidden = PhotoFacts(
        photo_id="a",
        setting="office",
        people=(PersonFacts(descriptor="man from behind", faces_visible=False),),
    )
    assert not is_identity_change(hidden, photo("b", "office", people=("someone else",)))


# --- connective object --------------------------------------------------- #


def test_connective_object_is_the_one_that_recurs() -> None:
    photos = [
        photo("a", "office", objects=("cardboard milk carton", "doorway")),
        photo("b", "office", objects=("cardboard milk carton",)),
        photo("c", "office", objects=("birthday cake",)),
    ]
    assert pick_connective_object(photos) == "cardboard milk carton"


def test_a_repeat_inside_one_photo_does_not_win() -> None:
    """Counted over photos, not occurrences: one photo listing an object three times is not
    a thread running through the film."""
    photos = [
        photo("a", "office", objects=("balloons", "balloons", "balloons")),
        photo("b", "office", objects=("doorway",)),
        photo("c", "office", objects=("doorway",)),
    ]
    assert pick_connective_object(photos) == "doorway"


def test_no_recurring_object_returns_none() -> None:
    photos = [photo("a", "office", objects=("x",)), photo("b", "office", objects=("y",))]
    assert pick_connective_object(photos) is None


def test_ties_break_alphabetically_for_determinism() -> None:
    photos = [
        photo("a", "office", objects=("apron", "zip line")),
        photo("b", "office", objects=("apron", "zip line")),
    ]
    assert pick_connective_object(photos) == "apron"
