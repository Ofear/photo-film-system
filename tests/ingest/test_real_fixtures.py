"""Ingest run against the reference corpus.

The reference photos are the section's real acceptance evidence: 48 prepared anchors whose
shape and content are known, and `image48.jpeg`, the actual file that produced the sideways
clip. Everything here skips cleanly when the corpus is absent.
"""

from __future__ import annotations

from PIL import Image

from pfs_contracts.fakes import FakeStorage
from pfs_ingest import (
    ANCHOR_16X9,
    AnchorFeature,
    Box,
    FeatureKind,
    IngestPipeline,
    KeySpace,
    StaticFeatureSource,
    hamming,
    max_ratio_box,
    phash_hex,
    plan_crop,
    read_orientation_tag,
)
from pfs_ingest.normalize import encode_png

from .conftest import CORPUS_MARKS, FIXTURE_ANCHORS, REFERENCE_ROTATED_JPEG, raw_from_path

#: The whole module is the reference-corpus tier: real 2560x1440 files, full-resolution
#: processing. Selected with `-m fixtures`; skipped entirely where the corpus is absent.
pytestmark = CORPUS_MARKS

#: The crop the human actually used on `image48` once rotated upright, from the playbook's
#: Stage 3 table: `-rotate 90 then 1500x844+0+400`.
REFERENCE_IMAGE48_CROP = Box(x=0, y=400, w=1500, h=844)


#: A deliberate cross-section rather than the first N: two chain frames, a brand asset, the
#: 1-bit `black.png` and the RGBA `img37`. The two non-RGB files are the ones that exercise
#: `to_rgb`, and taking files alphabetically happened to miss the RGBA one entirely.
BATCH = (
    "chain_clip_10_img123_to_img113.png",
    "chain_clip_17_img15_to_img125.png",
    "bettersky_16x9.png",
    "black.png",
    "img37_16x9.png",
)


def test_the_real_rotated_jpeg_ingests_upright() -> None:
    """The whole bug, end to end, on the real file. Stored 2000x1500 with Orientation=6; the
    anchor must be 2560x1440, flag-free, and content-verified."""
    storage = FakeStorage()
    pipeline = IngestPipeline(storage=storage, keys=KeySpace(tenant="t", project="p"))
    report = pipeline.ingest([raw_from_path(REFERENCE_ROTATED_JPEG)])

    asset = report.assets[0]
    assert asset.exif_orientation == 6
    assert (asset.raw_width, asset.raw_height) == (2000, 1500)
    assert asset.size == (1500, 2000), "the record must hold displayed dimensions"

    anchor = report.anchors[0]
    assert anchor.ok
    assert anchor.verification is not None
    assert anchor.verification.size == (2560, 1440)
    assert read_orientation_tag(storage.get(anchor.key)) == 1


def test_the_anchor_content_is_the_upright_picture_not_the_stored_one() -> None:
    """A shape check cannot tell these apart. This one can: the anchor is compared against a
    crop taken from the correctly-rotated image, and against the sideways alternative."""
    with Image.open(REFERENCE_ROTATED_JPEG) as stored:
        stored.load()
        sideways = stored.convert("RGB")
    upright = sideways.transpose(Image.Transpose.ROTATE_270)
    assert upright.size == (1500, 2000)

    pipeline = IngestPipeline(storage=FakeStorage(), keys=KeySpace(tenant="t", project="p"))
    anchor = pipeline.ingest([raw_from_path(REFERENCE_ROTATED_JPEG)]).anchors[0]

    plan = plan_crop(upright.size, fmt=ANCHOR_16X9)
    expected = upright.crop(
        (plan.box.x, plan.box.y, plan.box.right, plan.box.bottom)
    ).resize(ANCHOR_16X9.size, Image.Resampling.LANCZOS)
    wrong = sideways.crop((0, 0, 1500, 844)).resize(ANCHOR_16X9.size, Image.Resampling.LANCZOS)

    assert hamming(anchor.phash, phash_hex(expected)) <= 2
    assert hamming(anchor.phash, phash_hex(wrong)) > 6, "sideways content would not be caught"


def test_the_planner_derives_the_reference_crop_shape() -> None:
    """The human crop was `1500x844+0+400`. The planner must derive the same full-width 16:9
    shape; the offset is a composition choice, so it is only checked to be a legal one."""
    upright_size = (1500, 2000)  # image48 stored 2000x1500, displayed portrait
    assert max_ratio_box(upright_size, ANCHOR_16X9.ratio)[:2] == (
        REFERENCE_IMAGE48_CROP.w,
        REFERENCE_IMAGE48_CROP.h,
    )
    plan = plan_crop(upright_size, fmt=ANCHOR_16X9)
    assert plan.box.w == REFERENCE_IMAGE48_CROP.w
    assert 0 <= plan.box.y <= upright_size[1] - plan.box.h


def test_a_face_box_in_the_reference_crop_region_is_kept() -> None:
    """Given geometry inside the region the human chose, the planner must keep it whole."""
    face = AnchorFeature(
        kind=FeatureKind.FACE,
        label="doron",
        box=Box(x=500, y=REFERENCE_IMAGE48_CROP.y + 100, w=300, h=300),
    )
    storage = FakeStorage()
    pipeline = IngestPipeline(
        storage=storage,
        keys=KeySpace(tenant="t", project="p"),
        features=StaticFeatureSource(default=(face,)),
    )
    anchor = pipeline.ingest([raw_from_path(REFERENCE_ROTATED_JPEG)]).anchors[0]
    assert anchor.plan.kept == ("doron",)
    assert anchor.plan.box.contains(face.box)  # type: ignore[arg-type]
    assert anchor.ok


def test_prepared_reference_anchors_pass_through_unchanged() -> None:
    """The 48 fixture anchors are already 16:9 at 2K. Ingesting one must be a no-op crop: same
    shape, no upscale, no problems. A pipeline that "improves" an already-correct anchor is a
    pipeline that will move a chain frame off its join."""
    path = sorted(FIXTURE_ANCHORS.glob("chain_clip_*.png"))[0]
    storage = FakeStorage()
    pipeline = IngestPipeline(storage=storage, keys=KeySpace(tenant="t", project="p"))
    report = pipeline.ingest([raw_from_path(path)])
    anchor = report.anchors[0]
    assert anchor.plan.free_axis == "none"
    assert anchor.plan.box == Box(x=0, y=0, w=2560, h=1440)
    assert anchor.plan.upscale_factor == 1.0
    assert anchor.verification is not None
    assert anchor.verification.problems == ()

    with Image.open(path) as source:
        original = source.convert("RGB")
    assert hamming(anchor.phash, phash_hex(original)) == 0


def test_a_batch_of_real_anchors_all_verify() -> None:
    paths = [FIXTURE_ANCHORS / name for name in BATCH]
    assert all(p.exists() for p in paths), "the corpus no longer contains the named files"
    pipeline = IngestPipeline(storage=FakeStorage(), keys=KeySpace(tenant="t", project="p"))
    report = pipeline.ingest([raw_from_path(p) for p in paths])
    assert report.rejected == ()
    assert report.failed_anchors == ()
    # One anchor per duplicate group, not per file: the corpus contains re-takes of the same
    # transition (clip_11 / clip_11b), and cropping the same picture twice is wasted work.
    assert len(report.anchors) == len(report.dedupe.groups)
    assert 0 < len(report.anchors) <= len(paths)
    for anchor in report.anchors:
        assert anchor.verification is not None
        assert anchor.verification.size == (2560, 1440)


def test_a_real_photo_still_carrying_its_flag_would_be_rejected() -> None:
    """Simulates the actual regression: an anchor written by a naive pipeline that carried the
    orientation tag onto the artifact. Correct-looking pixels, still broken."""
    from pfs_ingest import verify_anchor

    from .conftest import exif_jpeg

    path = sorted(FIXTURE_ANCHORS.glob("chain_clip_*.png"))[1]
    with Image.open(path) as source:
        rendered = source.convert("RGB")
    clean = verify_anchor(
        encode_png(rendered), asset_id="a", anchor_key="k", expected_phash=phash_hex(rendered)
    )
    assert clean.ok

    flagged = verify_anchor(
        exif_jpeg(rendered, 6), asset_id="a", anchor_key="k", expected_phash=phash_hex(rendered)
    )
    assert not flagged.ok
    assert {p.code for p in flagged.blocking} == {"ANCHOR_ORIENTATION_FLAG"}


def test_every_fixture_anchor_is_the_single_required_shape() -> None:
    """The premise the rest of the corpus rests on: all 48 prepared anchors are 16:9 at 2K.
    Keyframe mode inherits the ratio from the anchors, so a single odd one would silently
    change a clip's output shape."""
    sizes = set()
    for path in sorted(FIXTURE_ANCHORS.glob("*.png")):
        with Image.open(path) as image:
            sizes.add(image.size)
    assert sizes == {(2560, 1440)}
