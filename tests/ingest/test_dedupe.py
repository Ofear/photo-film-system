"""Near-duplicate detection, including on real fixture photos."""

from __future__ import annotations

import io

from PIL import Image, ImageEnhance

from pfs_ingest import DEFAULT_THRESHOLD, Deduper, dedupe, normalize
from pfs_ingest.fakes import synth_photo

from .conftest import (
    FIXTURE_ANCHORS,
    SMALL_CONFIG,
    TINY,
    norm,
    raw_from_path,
    requires_corpus,
    rotated_raw,
)


def _asset(image: Image.Image, name: str):
    return norm(image, name).asset


def test_exact_duplicate_collapses() -> None:
    image = synth_photo(TINY, seed=1)
    report = dedupe([_asset(image, "a.png"), _asset(image, "b.png")])
    assert len(report.groups) == 1
    assert report.groups[0].exact == report.groups[0].duplicates


def test_distinct_photos_stay_distinct() -> None:
    assets = [_asset(synth_photo(TINY, seed=s), f"{s}.png") for s in (1, 2, 3, 4)]
    report = dedupe(assets)
    assert len(report.groups) == 4
    assert report.duplicate_ids == ()


def test_near_duplicate_survives_resize_brightness_and_re_encode() -> None:
    """The pptx case: the same picture exported at another size and quality."""
    original = synth_photo((256, 192), seed=11)
    twin = ImageEnhance.Brightness(
        original.resize((128, 96), Image.Resampling.LANCZOS)
    ).enhance(1.2)
    buffer = io.BytesIO()
    twin.save(buffer, format="JPEG", quality=60)
    buffer.seek(0)
    with Image.open(buffer) as lossy:
        lossy.load()

    report = dedupe([_asset(original, "original.png"), _asset(lossy, "twin.jpg")])
    assert len(report.groups) == 1, "near-duplicate was not caught"
    assert report.groups[0].exact == (), "not byte-identical, so not an exact duplicate"


def test_a_sideways_copy_dedupes_against_its_upright_twin() -> None:
    upright = synth_photo(TINY, seed=12)
    assets = [
        norm(upright, "upright.png").asset,
        normalize(rotated_raw(upright, "flagged.jpg"), config=SMALL_CONFIG).asset,
    ]
    assert len(dedupe(assets).groups) == 1


def test_representative_is_the_first_asset_seen() -> None:
    image = synth_photo(TINY, seed=13)
    first, second = _asset(image, "aaa.png"), _asset(image, "zzz.png")
    group = dedupe([first, second]).groups[0]
    assert group.representative == first.asset_id
    assert group.duplicates == (second.asset_id,)


def test_threshold_is_a_knob() -> None:
    """Zero tolerance keeps only byte-for-byte-perceptual matches apart from exact ones."""
    a = _asset(synth_photo(TINY, seed=14), "a.png")
    b = _asset(synth_photo(TINY, seed=15), "b.png")
    assert len(dedupe([a, b], threshold=0).groups) == 2
    assert len(dedupe([a, b], threshold=64).groups) == 1


def test_deduper_reports_the_distance_for_a_gate_a_override() -> None:
    deduper = Deduper()
    a = _asset(synth_photo(TINY, seed=16), "a.png")
    b = _asset(synth_photo(TINY, seed=17), "b.png")
    deduper.extend([a, b])
    assert deduper.distance(a, b) > DEFAULT_THRESHOLD
    assert deduper.distance(a, a) == 0


def test_add_returns_the_group_it_landed_in() -> None:
    deduper = Deduper()
    image = synth_photo(TINY, seed=18)
    first = deduper.add(_asset(image, "one.png"))
    second = deduper.add(_asset(image, "two.png"))
    assert first.representative == second.representative
    assert second.size == 2


@requires_corpus
def test_real_fixture_photos_are_not_confused_with_each_other() -> None:
    """The threshold has to survive real content: 12 anchors from the same shoot, same
    location, same people. Any collapse here would silently drop a photo from a film."""
    paths = sorted(FIXTURE_ANCHORS.glob("chain_clip_*.png"))[:12]
    assets = [normalize(raw_from_path(path)).asset for path in paths]
    report = dedupe(assets)
    # Measured on the real corpus: the 12 files are 7 distinct transitions plus 5 re-takes
    # (clip_11b, 12b, 13b, 14b, 16b are second attempts at the same pair of photos). Dedupe
    # collapses each re-take onto its original and keeps all 7 transitions apart.
    by_id = {a.asset_id: name for a, name in zip(assets, [p.name for p in paths], strict=True)}
    transitions = {name.split("_")[2].rstrip("b") for name in by_id.values()}
    assert len(report.groups) == len(transitions) == 7
    for group in report.groups:
        clips = {by_id[i].split("_")[2].rstrip("b") for i in (group.representative, *group.duplicates)}
        assert len(clips) == 1, f"unrelated clips collapsed together: {clips}"


@requires_corpus
def test_a_real_photo_matches_its_own_lossy_re_export() -> None:
    path = sorted(FIXTURE_ANCHORS.glob("chain_clip_*.png"))[0]
    original = normalize(raw_from_path(path))
    buffer = io.BytesIO()
    original.image.resize((1280, 720), Image.Resampling.LANCZOS).save(
        buffer, format="JPEG", quality=55
    )
    buffer.seek(0)
    with Image.open(buffer) as lossy:
        lossy.load()
    report = dedupe([original.asset, _asset(lossy, "export.jpg")])
    assert len(report.groups) == 1
