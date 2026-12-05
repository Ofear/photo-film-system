"""End-to-end ingest: a mixed drop in, verified anchors out.

This is the section's own acceptance test. Mixed-orientation input must produce correct 16:9
2560x1440 anchors with no sideways output, duplicates must collapse, and a crop that cut a
face or clipped text must be reported rather than shipped.
"""

from __future__ import annotations

import io

from PIL import Image

from pfs_contracts.domain.enums import Severity
from pfs_contracts.fakes import FakeStorage, FakeVisionProvider
from pfs_ingest import (
    AnchorFeature,
    Box,
    FeatureKind,
    IngestPipeline,
    KeySpace,
    StaticFeatureSource,
    VisionFeatureSource,
    hamming,
    phash_hex,
    read_orientation_tag,
)
from pfs_ingest.fakes import synth_photo
from pfs_ingest.normalize import encode_png

from .conftest import (
    SMALL_16X9,
    SMALL_CONFIG,
    TINY,
    TINY_PORTRAIT,
    as_raw,
    fixtures_tier,
    half_means,
    rotated_raw,
    sided_image,
)


def face_feature(x: int, y: int, w: int = 260, h: int = 260) -> AnchorFeature:
    return AnchorFeature(kind=FeatureKind.FACE, box=Box(x=x, y=y, w=w, h=h))


@fixtures_tier
def test_a_mixed_orientation_drop_produces_correct_anchors(full_pipeline: IngestPipeline) -> None:
    """The done-when condition, at the real resolution on real-sized photos. Four inputs:
    landscape, portrait, EXIF-rotated portrait, and the smallest one the reference film used.
    Every anchor must come out 2560x1440, upright, flag-free and verified."""
    landscape = synth_photo((2400, 1600), seed=50, faces=((900, 500, 300, 300),))
    portrait = synth_photo((1500, 2000), seed=51, faces=((600, 500, 300, 300),))
    rotated_upright = synth_photo((1500, 2000), seed=52, faces=((600, 400, 300, 300),))
    small = synth_photo((500, 667), seed=53)

    report = full_pipeline.ingest(
        [
            as_raw(landscape, "image39.png"),
            as_raw(portrait, "image47.png"),
            rotated_raw(rotated_upright, "image48.jpeg"),
            as_raw(small, "image83.png"),
        ]
    )

    assert report.rejected == ()
    assert len(report.anchors) == 4
    assert report.failed_anchors == ()
    for anchor in report.anchors:
        assert anchor.verification is not None
        assert anchor.verification.size == (2560, 1440), "not the single required ratio"
        assert anchor.verification.orientation_tag == 1, "an anchor must carry no flag"
        assert anchor.format.name == "16x9"


def test_the_exif_rotated_photo_is_not_sideways(pipeline: IngestPipeline) -> None:
    """Verified by content, not by dimensions: the anchor from the flagged JPEG must match the
    anchor from the same picture supplied upright. A sideways 2560x1440 anchor passes a shape
    check and fails this one."""
    upright = synth_photo(TINY_PORTRAIT, seed=54, faces=((56, 42, 30, 30),))
    report = pipeline.ingest(
        [as_raw(upright, "upright.png"), rotated_raw(upright, "flagged.jpeg")]
    )
    # Same picture, so dedupe collapses them into one group — itself proof the rotation was
    # corrected before hashing.
    assert len(report.dedupe.groups) == 1
    assert len(report.anchors) == 1

    separate = IngestPipeline(
        storage=FakeStorage(),
        keys=KeySpace(tenant="t", project="p"),
        fmt=pipeline.fmt,
        config=pipeline.config,
    )
    flagged_only = separate.ingest([rotated_raw(upright, "flagged.jpeg")])
    assert hamming(report.anchors[0].phash, flagged_only.anchors[0].phash) <= 2


def test_the_rotation_direction_survives_to_the_final_anchor(pipeline: IngestPipeline) -> None:
    """The assertion is on the *stored anchor*, not on an intermediate.

    Two failures hide behind a correct-looking shape and only a final-artifact check on an
    asymmetric picture catches both: a rotation applied backwards, and a rotation applied twice
    because the mid-pipeline PNG write carried `Orientation=6` onto the artifact and the next
    reader honoured it. Red starts on the left half of the displayed picture and must still be
    on the left half of the anchor that goes to the model.
    """
    upright = sided_image()
    report = pipeline.ingest([rotated_raw(upright, "image48.jpeg")])
    anchor = report.anchors[0]
    assert anchor.ok

    stored = pipeline.storage.get(anchor.key)  # type: ignore[attr-defined]
    assert read_orientation_tag(stored) == 1, "the anchor must carry no flag for anyone to honour"
    with Image.open(io.BytesIO(stored)) as persisted:
        persisted.load()
        assert persisted.size == pipeline.fmt.size
        (left_red, left_blue), (right_red, right_blue) = half_means(persisted)

    assert left_red > right_red, "red moved off the left half: rotated backwards or twice"
    assert left_blue < right_blue
    assert left_red > left_blue and right_blue > right_red


def test_a_sideways_anchor_would_be_caught(pipeline: IngestPipeline) -> None:
    """The negative half of the previous test: a transposed anchor is not perceptually the
    upright one, so the drift check rejects it even at the right pixel count."""
    upright = synth_photo(TINY_PORTRAIT, seed=55)
    report = pipeline.ingest([as_raw(upright, "p.png")])
    good = report.anchors[0]
    with Image.open(io.BytesIO(pipeline.storage.get(good.key))) as stored:  # type: ignore[attr-defined]
        stored.load()
    sideways = stored.transpose(Image.Transpose.ROTATE_90).resize(pipeline.fmt.size)
    assert hamming(good.phash, phash_hex(sideways)) > 6


def test_duplicates_collapse_and_only_the_representative_is_anchored(
    pipeline: IngestPipeline,
) -> None:
    image = synth_photo((256, 192), seed=56)
    smaller = image.resize((128, 96), Image.Resampling.LANCZOS)
    report = pipeline.ingest(
        [as_raw(image, "image22.png"), as_raw(smaller, "image22-copy.png")]
    )
    assert len(report.assets) == 2
    assert len(report.anchors) == 1, "the duplicate must not be cropped and verified twice"
    assert report.dedupe.duplicate_ids
    assert any(p.code == "DUPLICATES_COLLAPSED" for p in report.problems)


def test_representatives_are_the_assets_that_have_an_anchor(pipeline: IngestPipeline) -> None:
    """`docs/ccr/pipeline-integration-findings.md` §3: `.assets` and `.anchors` are not 1:1, and
    a consumer iterating `.assets` to analyse photos pays for a VLM call per duplicate and hands
    the planner the same photo twice. `representatives` is the accessor that means "one item of
    work per photo", and the relationship it encodes is asserted here rather than described.
    """
    image = synth_photo((256, 192), seed=56)
    smaller = image.resize((128, 96), Image.Resampling.LANCZOS)
    other = synth_photo((256, 192), seed=91)
    report = pipeline.ingest(
        [
            as_raw(image, "image22.png"),
            as_raw(smaller, "image22-copy.png"),
            as_raw(other, "image91.png"),
        ]
    )

    assert len(report.assets) == 3
    reps = report.representatives
    assert len(reps) == len(report.anchors) == 2
    assert {a.asset_id for a in reps} == set(report.anchor_by_asset)
    # The difference between the two collections is exactly the dedupe duplicates -- the claim
    # the docstring makes, measured.
    assert set(report.unanchored_ids) == set(report.dedupe.duplicate_ids)
    assert {a.asset_id for a in report.assets} - {a.asset_id for a in reps} == set(
        report.dedupe.duplicate_ids
    )


def test_representatives_are_in_assets_order(pipeline: IngestPipeline) -> None:
    """So a consumer's per-photo work is ordered the same way twice, like `analyze_corpus`."""
    photos = [as_raw(synth_photo((256, 192), seed=s), f"image{s}.png") for s in (11, 12, 13)]
    report = pipeline.ingest(photos)
    order = [a.asset_id for a in report.assets]
    assert [a.asset_id for a in report.representatives] == [
        i for i in order if i in report.anchor_by_asset
    ]


def test_originals_are_content_addressed_and_written_once(
    storage: FakeStorage, keys: KeySpace
) -> None:
    pipeline = IngestPipeline(storage=storage, keys=keys, fmt=SMALL_16X9, config=SMALL_CONFIG)
    image = synth_photo(TINY, seed=57)
    raw = as_raw(image, "image15.png")
    report = pipeline.ingest([raw, raw])
    asset = report.assets[0]
    assert asset.original_key == f"t_test/p_test/originals/{asset.sha256}.png"
    assert storage.get(asset.original_key) == raw.data, "the original is stored verbatim"
    assert asset.normalized_key == f"t_test/p_test/normalized/{asset.asset_id}.png"
    assert read_orientation_tag(storage.get(asset.normalized_key)) == 1


def test_the_original_keeps_its_exif_while_the_derivatives_do_not(
    storage: FakeStorage, keys: KeySpace
) -> None:
    """Originals are archival: they are stored exactly as uploaded, flag included. Everything
    derived from them is flag-free."""
    pipeline = IngestPipeline(storage=storage, keys=keys, fmt=SMALL_16X9, config=SMALL_CONFIG)
    upright = synth_photo(TINY_PORTRAIT, seed=58)
    report = pipeline.ingest([rotated_raw(upright, "image48.jpeg")])
    asset = report.assets[0]
    assert read_orientation_tag(storage.get(asset.original_key)) == 6
    assert read_orientation_tag(storage.get(asset.normalized_key)) == 1
    assert read_orientation_tag(storage.get(report.anchors[0].key)) == 1


def test_unusable_files_are_reported_not_fatal(pipeline: IngestPipeline) -> None:
    report = pipeline.ingest_uploads(
        [
            ("image1.png", encode_png(synth_photo(TINY, seed=59))),
            ("Sia - Unstoppable.mp3", b"ID3\x04not audio"),
            ("thumbnail.png", encode_png(synth_photo((50, 40), seed=60))),
        ]
    )
    assert len(report.anchors) == 1
    assert {name for name, _ in report.rejected} == {"Sia - Unstoppable.mp3", "thumbnail.png"}


def test_a_cut_face_is_reported_against_the_asset(pipeline: IngestPipeline) -> None:
    """A 1:3 portrait cannot keep two faces 2500px apart at 16:9. The one that loses is named
    in the report, so Gate A sees a decision instead of a beheaded subject in a clip."""
    tall = synth_photo((250, 750), seed=61, faces=((100, 25, 50, 50), (100, 675, 50, 50)))
    pipeline.features = StaticFeatureSource(
        default=(
            AnchorFeature(
                kind=FeatureKind.FACE, label="hero", box=Box(x=100, y=25, w=50, h=50), weight=5.0
            ),
            AnchorFeature(kind=FeatureKind.FACE, label="second", box=Box(x=100, y=675, w=50, h=50)),
        )
    )
    report = pipeline.ingest([as_raw(tall, "image47.png")])
    anchor = report.anchors[0]
    assert anchor.plan.kept == ("hero",)
    assert anchor.plan.lost == ("second",)
    assert anchor.verification is not None
    assert {p.code for p in anchor.verification.problems} == {"FEATURE_DROPPED"}
    # A face dropped whole is the trade-off the reference project made and shipped, so it is
    # reported and does not block. A face *sliced* by the frame edge is what blocks.
    assert anchor.ok
    assert [p.severity for p in anchor.verification.problems] == [Severity.DEGRADING]
    assert any(anchor.asset_id in p.message for p in report.problems)


def _endcard(pipeline: IngestPipeline, text_y: int):
    """A card whose wordmark sits `text_y` down, plus a face heavy enough to win the crop.

    Geometry is quarter-scale against a quarter-scale anchor format, so the source:anchor ratio
    is unchanged — the text margin is defined in *anchor* pixels, and that ratio is what decides
    whether a given box clears the edge.
    """
    photo = synth_photo((250, 350), seed=62, text_boxes=((15, text_y, 220, 30),))
    pipeline.features = StaticFeatureSource(
        default=(
            AnchorFeature(
                kind=FeatureKind.FACE, label="hero", box=Box(x=100, y=287, w=50, h=50), weight=9.0
            ),
            AnchorFeature(
                kind=FeatureKind.TEXT, label="SHANA TOVA", box=Box(x=15, y=text_y, w=220, h=30)
            ),
        )
    )
    return pipeline.ingest([as_raw(photo, "endcard.png")])


def test_clipped_on_image_text_blocks_the_anchor(pipeline: IngestPipeline) -> None:
    """The wordmark straddles the crop edge: 8 of its 30 rows survive. Half a glyph is
    corruption, and corruption is blocking."""
    report = _endcard(pipeline, 175)
    anchor = report.anchors[0]
    assert anchor.plan.kept == ("hero",)
    assert not anchor.ok
    assert {p.code for p in anchor.verification.blocking} == {"TEXT_CLIPPED"}
    assert any(p.severity is Severity.BLOCKING for p in report.problems)


def test_text_lost_entirely_also_blocks(pipeline: IngestPipeline) -> None:
    """An end card that dropped its wordmark is not a trade-off, it is a broken card — unlike
    a dropped face, which the reference project deliberately shipped."""
    anchor = _endcard(pipeline, 75).anchors[0]
    assert anchor.plan.lost == ("SHANA TOVA",)
    assert not anchor.ok
    assert {p.code for p in anchor.verification.blocking} == {"FEATURE_DROPPED"}


def test_text_wholly_inside_the_crop_passes(pipeline: IngestPipeline) -> None:
    """The control: the same card with the wordmark clear of the edge must pass cleanly, or the
    check is just a way of rejecting everything."""
    anchor = _endcard(pipeline, 200).anchors[0]
    assert anchor.ok
    assert set(anchor.plan.kept) == {"hero", "SHANA TOVA"}
    assert anchor.verification is not None
    assert anchor.verification.problems == ()


def test_the_pipeline_runs_against_a_vision_provider(
    storage: FakeStorage, keys: KeySpace, tmp_path
) -> None:
    """Wired the way it will be in production: geometry comes from `VisionProvider`, consumed
    as a fake, with no ingest-side face detector."""
    upright = synth_photo(TINY_PORTRAIT, seed=63, faces=((56, 38, 30, 30),))
    pipeline = IngestPipeline(storage=storage, keys=keys, fmt=SMALL_16X9, config=SMALL_CONFIG)
    probe = pipeline.ingest([rotated_raw(upright, "image48.jpeg")])
    asset_id = probe.assets[0].asset_id

    provider = FakeVisionProvider(analyses={asset_id: {"face_boxes": [[56, 38, 30, 30]]}})
    wired = IngestPipeline(
        storage=FakeStorage(),
        keys=keys,
        fmt=SMALL_16X9,
        config=SMALL_CONFIG,
        features=VisionFeatureSource(provider=provider, scratch_dir=tmp_path),
    )
    report = wired.ingest([rotated_raw(upright, "image48.jpeg")])
    anchor = report.anchors[0]
    assert anchor.ok
    assert anchor.verification is not None
    assert anchor.verification.kept == ("face#0",)


def test_ingest_is_deterministic(storage: FakeStorage, keys: KeySpace) -> None:
    raws = [as_raw(synth_photo(TINY, seed=s), f"image{s}.png") for s in (64, 65)]
    kw = {"fmt": SMALL_16X9, "config": SMALL_CONFIG}
    first = IngestPipeline(storage=FakeStorage(), keys=keys, **kw).ingest(raws)
    second = IngestPipeline(storage=storage, keys=keys, **kw).ingest(raws)
    assert [a.asset_id for a in first.assets] == [a.asset_id for a in second.assets]
    assert [a.phash for a in first.anchors] == [a.phash for a in second.anchors]
    assert [a.plan for a in first.anchors] == [a.plan for a in second.anchors]
