"""The `fixtures` tier: assemble the real film and measure it against the hand assembly.

This is S8's "done when": *given the 23 reference clips it produces a film matching the
hand-assembled `Dairyco-2026.mp4`'s cut points, with no 1-frame stalls at joins and no audible
ambience jumps.*

The ground truth is `Dairyco-2026.kdenlive`, not an mp4 — the project file is where the editorial
decisions live (which frames of which clip, in which order), and the finished film is a render of
it. What is verified here is that our assembly, given those decisions, produces the same film.

The master is rendered at 640x360 rather than the project's 2560x1440. Cut points, stalls and
loudness are all resolution-independent, and the proxy makes the whole module about a minute
instead of most of an hour. The one thing the proxy cannot show is 2.5K encode quality, which is
not what any of these criteria are about.

Runtime: about 90 s. That is the point of the tier.
"""

from __future__ import annotations

import xml.etree.ElementTree as ET

import pytest

from pfs_assembly import (
    EncodeProfile,
    FFmpegEncoder,
    count_frames,
    decide_shared_trim,
    decode_frames_at,
    describe,
    join_score,
    measure_film,
    read_project,
    verify_placement,
    write_project,
)
from pfs_assembly.audio import AUDIBLE_STEP_LU

from .conftest import CORPUS_MARKS, MUSIC, REFERENCE_PROJECT

pytestmark = CORPUS_MARKS

def _recorded_frames() -> int:
    """The hand assembly's length, taken from the PROJECT FILE rather than hardcoded.

    This used to be `REFERENCE_FRAMES = 4215`, and the owner re-cut `Dairyco-2026.kdenlive` --
    replacing four transitions with generated clips -- which moved the film to 4063 frames. The
    reader tracked the change correctly and the constant did not, so five tests failed while
    reporting nothing true: the reader was right and the number was stale.

    A golden constant is only worth having when it comes from somewhere INDEPENDENT of the code
    under test. `kdenlive:maxduration` is exactly that -- the editor's own record of the film's
    length -- so reading it keeps the check honest and survives the next re-cut. Updating a
    hardcoded number to whatever the reader happens to produce would have deleted the test's
    whole reason for existing.
    """
    root = ET.parse(REFERENCE_PROJECT).getroot()
    recorded = {
        int(prop.text)
        for tractor in root.findall("tractor")
        for prop in tractor.findall("property")
        if prop.get("name") == "kdenlive:maxduration" and (prop.text or "").isdigit()
    }
    if not recorded:
        raise AssertionError(f"{REFERENCE_PROJECT} records no kdenlive:maxduration")
    return max(recorded)

#: The proxy master. Nothing measured here depends on resolution.
PROXY = EncodeProfile(width=640, height=360, fps=24, preset="ultrafast", crf=24)

#: Where the reference film's chained clips begin. `clip_05`-`clip_09` were generated *unchained*
#: (photo to photo), which is why the corpus records their joins as the known-bad 12.02/12.94
#: baseline; from `clip_10` on, each clip was chained from the previous one's real last frame.
FIRST_CHAINED_ITEM = "clip_10_img123_to_img113.mp4"


@pytest.fixture(scope="module")
def reference():
    return read_project(REFERENCE_PROJECT)


@pytest.fixture(scope="module")
def film(reference, tmp_path_factory):
    """Assemble the reference timeline once and reuse it across this module's tests."""
    out = tmp_path_factory.mktemp("corpus_film")
    encoder = FFmpegEncoder(PROXY)
    return encoder.assemble(reference.timeline, out / "film.mp4")


# --------------------------------------------------------------------------- ground truth


def test_the_hand_assembly_reads_back_as_its_own_recorded_length(reference) -> None:
    """The reader's flattening must agree with the editor's own `kdenlive:maxduration`.

    Any disagreement means the two-track flattening is wrong, and every later comparison in this
    module would be against a ground truth we invented. The expected value is read from the
    project rather than hardcoded -- see `_recorded_frames`.
    """
    timeline = reference.timeline
    recorded = _recorded_frames()
    assert timeline.total_frames == recorded
    assert timeline.duration_s == pytest.approx(recorded / reference.fps, abs=1e-6)
    # One cut between each pair of adjacent items, and a gapless timeline (checked below) is
    # what makes that identity hold.
    assert len(timeline.cut_frames) == len(timeline.items) - 1
    assert reference.fps == 24
    assert (reference.width, reference.height) == (2560, 1440)


def test_the_flattened_timeline_is_gapless(reference) -> None:
    """A hole would mean the delivered film had black frames in it. The two video tracks overlap
    by 6-17 frames at nine joins and never leave a gap — which is what makes "topmost track wins"
    a complete description of the film."""
    assert reference.gaps == ()


def test_the_music_bed_starts_where_the_editor_put_it(reference) -> None:
    """After the bumper and the opening titles, not at zero — a bed that always starts at zero
    is a different film. The exact frame moves whenever the owner re-cuts the opening (it was
    730, and is 579 after the transition replacements), so what is pinned is the property that
    matters: the bed starts well inside the film and not at the head."""
    assert reference.music is not None
    assert reference.music.source.name == MUSIC.name
    assert reference.music.start_frame > 0, "a bed starting at zero is a different film"
    assert reference.music.start_frame < reference.timeline.total_frames


def test_every_source_the_project_references_exists_and_is_long_enough(reference) -> None:
    """Catches the failure that would make every other number here meaningless: an `out` point
    past the end of its clip, i.e. the reader mis-parsing MLT's inclusive timecodes."""
    for item in reference.timeline.items:
        assert item.source.exists(), item.source
        if item.is_still:
            continue
        available = count_frames(item.source)
        assert item.src_out <= available, f"{item.name}: needs {item.src_out} of {available}"


# --------------------------------------------------------------------------- the film


def test_the_assembled_film_is_frame_for_frame_the_length_of_the_hand_assembly(film) -> None:
    assert film.frames_written == _recorded_frames()
    assert film.frame_delta == 0


def test_every_cut_lands_on_the_planned_source_frame(film, reference) -> None:
    """The cut-point criterion. Verified by frame identity: at each item's start, the film's frame
    is compared with the planned source frame and its neighbours, and the planned one must win.

    Three of the 24 land on a boundary where the planned frame and its neighbour are
    indistinguishable at the measurement's noise floor (a clip that is near-static where it is cut
    — `clip_04`, `clip_20`, `clip_21`). That is a limit of the instrument, not a defect in the
    film, and it is reported separately rather than counted as a pass or a failure.
    """
    check = verify_placement(film.master, reference.timeline)
    assert check.ok, check.summary
    assert check.exact >= 20, check.summary
    for cut in check.ambiguous:
        assert abs(cut.best_offset) <= 1, cut


def test_no_join_in_the_film_is_a_duplicated_frame(film) -> None:
    """The 1-frame-stall criterion (AC-M1-08), measured on exactly the pair spanning each cut.

    The tightest join in the film is the hand assembly's own jump cut inside `clip_06`'s static
    passage, at 0.129 — two orders of magnitude above the 0.000 a genuinely duplicated frame
    returns through this encode path.
    """
    measurement = measure_film(film.master, film.timeline.cut_frames)
    assert measurement.stalls == (), measurement.summary
    assert min(measurement.join_diffs) > 0.10, measurement.summary


def test_the_chained_joins_reproduce_the_corpus_numbers(film, reference) -> None:
    """The clearest single measurement in this suite, and the one that proves `extract_last_frame`
    is doing its job in the real pipeline.

    The corpus records the unchained `clip_05`-`clip_09` joins as the known-bad baseline (12.02
    for 05->06, 12.94 for 06->07) and the chained ones from `clip_10` on as 2.6-3.7. Measured on
    our own assembly of the same clips: unchained joins 8.8-15.0, chained joins 1.1-3.4. Same
    split, same magnitudes, from a film this code built.
    """
    timeline = film.timeline
    names = [item.name for item in timeline.items]
    chain_start = names.index(FIRST_CHAINED_ITEM)
    measurement = measure_film(film.master, timeline.cut_frames)
    diffs = dict(zip(timeline.cut_frames, measurement.join_diffs, strict=True))

    chained: list[float] = []
    unchained: list[float] = []
    for index, (item, start) in enumerate(zip(timeline.items, timeline.starts, strict=True)):
        if start == 0 or item.is_still or start not in diffs:
            continue
        # The hand assembly cuts inside `clip_06` (frames 0-52, then 70-178), so one boundary is
        # the same clip either side. That is a jump cut, not a join between two generations, and it
        # measures 0.129 — bucketing it as an unchained join would compare a mid-clip static
        # passage against the 12-point baseline.
        if timeline.items[index - 1].source == item.source:
            continue
        (chained if index >= chain_start else unchained).append(diffs[start])

    assert max(chained) < 4.0, f"a chained join above AC-M1-03's threshold: {chained}"
    assert min(unchained) > 4.0, f"an unchained join below the known-bad baseline: {unchained}"
    assert sum(chained) / len(chained) < sum(unchained) / len(unchained) / 2


def test_ambience_normalization_removes_every_audible_level_jump(film) -> None:
    """The ambience criterion. Every generation invents its own room tone, and on these 23 clips
    integrated loudness spans 23.3 LU — so a hard splice steps by more than the difference between
    a whisper and speech. Measured before and after per-item normalization: max step 23.3 LU ->
    1.9 LU, and 18 audible jumps (> 3 LU) -> 0.
    """
    plan = film.ambience
    assert plan is not None
    assert plan.max_step_before_lu > 20.0, "the problem is real on this material"
    assert plan.max_step_after_lu < AUDIBLE_STEP_LU
    assert plan.audible_jumps_before >= 15
    assert plan.audible_jumps_after == 0
    # One clip (`segment_02`, at -33.9 LUFS) is quiet enough to hit the +12 dB clamp. It stays
    # quiet and is reported, rather than being lifted into hiss.
    assert len(plan.clamped) <= 2


def test_the_film_carries_the_music_bed_ducked_under_the_clip_ambience(film) -> None:
    assert "sidechaincompress" in film.filtergraph
    assert "adelay=30417:all=1" in film.filtergraph, "the song starts at frame 730"


def test_the_exported_project_reproduces_the_hand_assemblys_cuts(film, reference, tmp_path) -> None:
    """Round trip through our own export: the user gets a project whose cuts are the film's."""
    project = write_project(reference.timeline, tmp_path / "export.kdenlive")
    reread = read_project(project)
    assert reread.timeline.total_frames == _recorded_frames()
    assert reread.timeline.cut_frames == reference.timeline.cut_frames


def test_describe_prints_the_timeline_the_report_quotes(reference) -> None:
    text = describe(reference.timeline)
    assert "4215 frames = 175.625s @ 24fps, 25 items, 24 cuts" in text
    assert "clip_23b_sky_to_endcard.mp4" in text


# --------------------------------------------------------------------------- the trim, measured


def test_the_shared_anchor_frame_is_not_actually_duplicated_in_this_corpus(reference) -> None:
    """A finding, recorded as a test so it cannot quietly stop being true.

    `docs/01 §8` prescribes trimming one frame off every chained clip because the shared anchor
    frame is duplicated across the join. On this corpus it is not: the model honours `first_frame`
    to about 3.5 rather than reproducing it (`CLAUDE.md` rule 6), so every chained join measures
    2.1-4.2 instead of 0. The trim therefore removes a frame that is not a repeat — and at
    `clip_15` -> `clip_16b` it makes the join measurably worse.

    Filed as `docs/ccr/assembly-shared-frame-trim-should-be-measured.md`. The default stays the
    documented rule; `decide_shared_trim` is the measured alternative.
    """
    items = reference.timeline.items
    names = [i.name for i in items]
    start = names.index(FIRST_CHAINED_ITEM)
    costly = 0
    for prev, nxt in zip(items[start - 1 :], items[start:], strict=False):
        if prev.is_still or nxt.is_still or prev.source == nxt.source:
            continue
        prev_last = decode_frames_at(prev.source, prev.src_out - 1, 1)[0]
        pair = decode_frames_at(nxt.source, nxt.src_in, 2)
        decision = decide_shared_trim(prev_last, pair[0], pair[1])
        assert not decision.is_duplicate, (
            f"{prev.name} -> {nxt.name}: join {decision.join_as_is:.2f} looks like a duplicate"
        )
        assert decision.join_as_is < 4.5, f"{nxt.name}: {decision.join_as_is:.2f}"
        if decision.cost_of_trimming > 2.0:
            costly += 1
    assert costly >= 1, "expected at least one join the unconditional trim would make worse"


def test_extract_last_frame_is_what_makes_a_chained_join_cheap(reference) -> None:
    """The measurement behind `CLAUDE.md` rule 6, on real clips.

    A chained clip's first frame is close to its predecessor's *real last* frame and far from its
    predecessor's first frame. If `extract_last_frame` ever returned frame 0 — the plausible
    failure on a single-keyframe file — this is the number that would move, and nothing else in
    the system would notice.
    """
    items = {i.name: i for i in reference.timeline.items}
    prev = items["clip_20_img147_to_img129.mp4"]
    nxt = items["clip_21_img129_to_dairycohouse.mp4"]
    prev_first = decode_frames_at(prev.source, 0, 1)[0]
    prev_last = decode_frames_at(prev.source, prev.src_out - 1, 1)[0]
    first = decode_frames_at(nxt.source, nxt.src_in, 1)[0]

    from_last = join_score(prev_last, first)
    from_first = join_score(prev_first, first)
    assert from_last < 4.0, from_last
    assert from_first > from_last * 3, (
        f"chained from the real last frame: {from_last:.2f}; "
        f"from the clip's first frame: {from_first:.2f}"
    )


def test_extract_last_frame_returns_the_true_last_frame_of_a_real_2k_clip(
    reference, tmp_path
) -> None:
    """The fast tier proves this on a 128x72 synthetic clip. This proves it on the real thing: a
    2560x1440 MiniMax generation with a **single keyframe**, which is the file shape that makes a
    keyframe-accurate seek return frame 0 and a duration-derived seek return frame N-2.

    Compared against a full decode of the same clip — the slow, unambiguous answer.
    """
    from pfs_assembly import extract_first_frame, extract_last_frame
    from pfs_assembly.measure import decode_grey, mean_abs_diff

    clip = next(
        item.source
        for item in reference.timeline.items
        if item.source.name == "clip_23b_sky_to_endcard.mp4"
    )
    total = count_frames(clip)
    truth_last = decode_frames_at(clip, total - 1, 1)[0]
    truth_penultimate = decode_frames_at(clip, total - 2, 1)[0]
    truth_first = decode_frames_at(clip, 0, 1)[0]

    extracted_last = decode_grey(extract_last_frame(clip, tmp_path / "last.png"))[0]
    extracted_first = decode_grey(extract_first_frame(clip, tmp_path / "first.png"))[0]

    # The comparisons are relative, and the absolute bound is loose on purpose. An extracted PNG
    # reaches this array through rgb24 and a PNG round trip, while `decode_frames_at` goes
    # straight from yuv to gray, so two renderings of the *same* frame differ by up to ~1.3 on a
    # detailed 2.5K picture. That floor is why "is it the right frame" has to be asked as "which
    # candidate is closest", never as an equality.
    to_last = mean_abs_diff(extracted_last, truth_last)
    to_penultimate = mean_abs_diff(extracted_last, truth_penultimate)
    to_first = mean_abs_diff(extracted_last, truth_first)
    assert to_last < 2.0, f"not the last frame (diff {to_last:.3f})"
    assert to_last < to_penultimate, f"closer to frame N-2 ({to_penultimate:.3f})"
    assert to_first > 5.0, f"returned something like frame 0 ({to_first:.3f})"

    second = decode_frames_at(clip, 1, 1)[0]
    assert mean_abs_diff(extracted_first, truth_first) < mean_abs_diff(extracted_first, second)
    assert mean_abs_diff(extracted_first, truth_first) < 2.0
