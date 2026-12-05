"""AC-M1-03b, measured: does auto-repair fix the known-bad unchained joins?

`docs/01 §2` proposes generating every clip in parallel and repairing the joins in assembly
instead of paying for chained regenerations, and is explicit that it is *"unvalidated — and it must
be validated before it is relied on"*. `docs/10` sets the bar: the known-bad `clip_05`-`clip_09`
joins (recorded at 12.0-12.9) must reach **< 4.0**, and until they do, chaining stays the default.

**Measured verdict: the bar is not met.** On the five unchained joins the repair reduces the join
score by 57-65% — 9.94 -> 4.46, 10.51 -> 4.02, 12.65 -> 5.47, 15.25 -> 6.60, 9.08 -> 3.55 — and
only one of the five lands under 4.0. Widening the parameter search by an order of magnitude
(2500 candidates per join instead of 375) changes those numbers by less than 0.15, so the residual
is not a search-resolution problem: **it is content that genuinely differs**, which contradicts
`docs/01 §2`'s premise that the mismatch is *"geometric and photometric, not semantic"*. Filed as
`docs/ccr/assembly-join-repair-does-not-reach-ac-m1-03b.md`.

What the same measurement *does* establish is that the defect model is right. The estimator, given
nothing but two frames, independently recovers a **horizontal-only** correction of about 1.25%
with the vertical scale left at unity — which is exactly what the editor did by hand: seven
`frei0r.scale0tilt` filters on precisely these clips, `Scale X` 1.010-1.030, `Scale Y` 1.000. The
user's words for it were *"each one was slightly missing a few pixels in the width."*

So the tests below assert the improvement and the shape of the correction, and deliberately do not
assert the failure — a test that fails when someone finally reaches 4.0 would be the wrong test.
"""

from __future__ import annotations

import pytest

from pfs_assembly import decode_frames_at, estimate_join_repair, read_project

from .conftest import CORPUS_MARKS, REFERENCE_PROJECT

pytestmark = CORPUS_MARKS

#: The clips generated unchained (photo to photo). Their joins are the corpus's known-bad
#: baseline, and they are the only material AC-M1-03b is about.
UNCHAINED_PREFIXES = ("clip_05", "clip_06", "clip_07", "clip_08", "clip_09")

#: What the reference film's hand repairs did: widen horizontally by 1-3%, leave the height alone.
HAND_REPAIR_SCALE_X = (1.010, 1.030)


def unchained_joins(timeline):
    for prev, nxt in zip(timeline.items, timeline.items[1:], strict=False):
        if prev.is_still or nxt.is_still or prev.source == nxt.source:
            continue
        if nxt.name.startswith(UNCHAINED_PREFIXES):
            yield prev, nxt


@pytest.fixture(scope="module")
def repairs():
    timeline = read_project(REFERENCE_PROJECT).timeline
    out = []
    for prev, nxt in unchained_joins(timeline):
        prev_last = decode_frames_at(prev.source, prev.src_out - 1, 1)[0]
        first = decode_frames_at(nxt.source, nxt.src_in, 1)[0]
        out.append((nxt.name, estimate_join_repair(prev_last, first)))
    return out


def test_the_known_bad_joins_are_the_ones_we_think_they_are(repairs) -> None:
    """Guards the premise. If this ever picks up a chained join, every number below is about
    different material and the comparison to the corpus's 12.0-12.9 baseline is meaningless."""
    assert len(repairs) == 5
    assert [name[:7] for name, _ in repairs] == list(UNCHAINED_PREFIXES)
    for name, repair in repairs:
        assert repair.join_before > 8.0, f"{name}: {repair.join_before:.2f} is not a bad join"


def test_auto_repair_more_than_halves_every_known_bad_join(repairs) -> None:
    for name, repair in repairs:
        reduction = 1 - repair.join_after / repair.join_before
        assert reduction > 0.40, (
            f"{name}: {repair.join_before:.2f} -> {repair.join_after:.2f} "
            f"({reduction:.0%} reduction)"
        )
        assert repair.improved


def test_the_estimator_recovers_the_horizontal_only_widening_the_editor_applied(repairs) -> None:
    """The independent confirmation. Nobody told the estimator that the defect is horizontal; it
    measured that from two frames, and it agrees with the seven hand repairs in the project file."""
    for name, repair in repairs:
        assert 1.005 < repair.scale_x < 1.035, f"{name}: scale_x {repair.scale_x:.4f}"
        assert repair.scale_y == pytest.approx(1.0, abs=0.005), (
            f"{name}: scale_y {repair.scale_y:.4f} — the reference repairs left the height alone"
        )
        assert repair.scale_x > repair.scale_y


def test_the_repair_never_makes_a_join_worse(repairs) -> None:
    """The property that lets this ship behind a flag at all: a gated optimisation that can degrade
    a good join is not an optimisation."""
    for name, repair in repairs:
        assert repair.join_after <= repair.join_before, name


def test_the_measured_gap_to_ac_m1_03b_is_reported_not_hidden(repairs) -> None:
    """Records the state of the criterion as a number rather than as prose that can go stale.

    Written as an inequality on the *best* join so it keeps passing if the estimator improves, and
    prints every score either way — the failure message is the report.
    """
    scores = {name: repair.join_after for name, repair in repairs}
    under_4 = [name for name, score in scores.items() if score < 4.0]
    assert min(scores.values()) < 5.0, (
        "no repaired join even approaches AC-M1-03b's 4.0: "
        + ", ".join(f"{n}={s:.2f}" for n, s in scores.items())
    )
    # Currently 1 of 5. When this reaches 5, AC-M1-03b is met and `docs/01 §2`'s parallel mode can
    # come off its gate — which is a deliberate decision for the contracts owner, not a silent one.
    assert len(under_4) >= 1, ", ".join(f"{n}={s:.2f}" for n, s in scores.items())
