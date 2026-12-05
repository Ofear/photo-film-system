"""Shared fixtures for the QC suite.

Two kinds of test live here and they are deliberately separated:

* **Unit tests** drive the metrics with synthetic arrays. They need no corpus and no ffmpeg,
  so the metrics stay testable anywhere.
* **Golden-verdict tests** (`test_golden_verdicts.py`) run the real reference clips. The
  corpus is 244MB and read-only; it is never copied into the repo.
"""

from __future__ import annotations

import os
from pathlib import Path

import numpy as np
import pytest

from pfs_contracts.domain import (
    BrightnessClass,
    ClipRole,
    CoverageMode,
    DeviceFamily,
    EntryMode,
    Occluder,
    OccluderKind,
    TransitionSpec,
)
from pfs_qc import QCContext
from pfs_qc.decode import DecodedClip, ffmpeg_available

#: Where the labelled corpus lives. Overridable so the suite is not tied to one machine.
CORPUS = Path(
    os.environ.get(
        "PFS_FIXTURES",
        Path(__file__).resolve().parents[2] / "corpus",
    )
)
ANCHORS = CORPUS / "fixtures" / "anchors"
NEGATIVE = CORPUS / "fixtures" / "negative"

corpus_available = CORPUS.is_dir() and ANCHORS.is_dir() and ffmpeg_available()


def pytest_configure(config: pytest.Config) -> None:
    """Register the tier markers here rather than in `pyproject.toml`, which S7 does not own.

    Two tiers, because they have different costs and different jobs:

    * default (unmarked) -- pure arithmetic over synthetic arrays. No ffmpeg, no corpus,
      milliseconds. Run on every commit.
    * `fixtures` -- decodes the real 244MB labelled corpus. This is the golden-verdict tier
      and it is slow because it is doing the thing that makes it valuable.

    Run the fast tier with `-m "not fixtures"` and the golden tier with `-m fixtures`.
    """
    config.addinivalue_line(
        "markers",
        "fixtures: decodes the real reference corpus (slow; needs ffmpeg and the fixture set)",
    )


#: Tags a test into the slow tier.
fixtures_tier = pytest.mark.fixtures

#: Skips when the corpus or ffmpeg is missing, so the suite stays portable.
skip_without_corpus = pytest.mark.skipif(
    not corpus_available,
    reason=f"labelled corpus or ffmpeg unavailable (looked in {CORPUS})",
)

#: Both marks, for a module-level `pytestmark`. Must be a list: passing one `MarkDecorator`
#: as an argument to another makes it an *argument* rather than composing them, which
#: silently drops the skip -- the suite then fails instead of skipping on a machine with no
#: corpus, which is the opposite of portable.
CORPUS_MARKS = [fixtures_tier, skip_without_corpus]


def requires_corpus(fn):
    """Decorator form of `CORPUS_MARKS` for individual tests."""
    return fixtures_tier(skip_without_corpus(fn))


def make_spec(
    *,
    from_photo: str = "img_a",
    to_photo: str = "img_b",
    role: ClipRole = ClipRole.BODY,
    duration_s: int = 6,
    device_family: DeviceFamily = DeviceFamily.OBJECT_OCCLUSION,
    occluder_kind: OccluderKind | None = OccluderKind.CLOTH,
    brightness: BrightnessClass = BrightnessClass.BRIGHT,
    coverage: CoverageMode = CoverageMode.FULL_FRAME,
    entry: EntryMode = EntryMode.FROM_FRAME_EDGE,
) -> TransitionSpec:
    """A valid spec, defaulting to the shape that passes every structural check."""
    occluder = (
        None
        if occluder_kind is None
        else Occluder(
            kind=occluder_kind,
            source_object="white visitor coat",
            entry=entry,
            brightness_class=brightness,
            coverage=coverage,
        )
    )
    return TransitionSpec(
        from_photo=from_photo,
        to_photo=to_photo,
        role=role,
        duration_s=duration_s,
        device_family=device_family,
        occluder=occluder,
    )


def make_context(
    spec: TransitionSpec | None = None, *, clip_id: str = "clip_test", **kwargs: object
) -> QCContext:
    return QCContext(clip_id=clip_id, transition=spec or make_spec(), **kwargs)  # type: ignore[arg-type]


def synthetic_clip(
    n_frames: int = 30,
    *,
    height: int = 180,
    width: int = 320,
    motion: float = 40.0,
    base: float = 120.0,
    seed: int = 7,
) -> DecodedClip:
    """A clip with real frame-to-frame change, built from noise.

    `motion` scales the per-frame perturbation. The default produces a diff series
    comfortably above the mean-motion floor so a test that cares about one metric is not
    tripped by another.
    """
    rng = np.random.default_rng(seed)
    frames = np.empty((n_frames, height, width), dtype=np.float32)
    current = rng.uniform(base - 40, base + 40, size=(height, width)).astype(np.float32)
    for i in range(n_frames):
        current = np.clip(current + rng.normal(0, motion, size=current.shape), 0, 255)
        frames[i] = current
    return DecodedClip(frames=frames, fps=6.0)


def frozen_clip(n_frames: int = 30, *, frozen_from: int = 12, **kwargs: object) -> DecodedClip:
    """A clip that holds its last frame from `frozen_from` onward."""
    clip = synthetic_clip(n_frames, **kwargs)  # type: ignore[arg-type]
    frames = clip.frames.copy()
    frames[frozen_from:] = frames[frozen_from]
    return DecodedClip(frames=frames, fps=clip.fps)


@pytest.fixture
def clip() -> DecodedClip:
    return synthetic_clip()


@pytest.fixture
def spec() -> TransitionSpec:
    return make_spec()


@pytest.fixture
def context(spec: TransitionSpec) -> QCContext:
    return make_context(spec)
