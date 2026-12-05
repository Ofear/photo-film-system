"""`FakeEncoder` — a deterministic, offline, instant `Encoder`.

The fakes are deliverables, not scaffolding (`docs/08 §1`). Two audiences:

* **Other sections.** The orchestrator's assembly step, the API's delivery endpoints and the
  telemetry ledger all need *an* `Encoder` to sequence and instrument; none of them needs H.264.
  Handing them this means their suites stay millisecond-fast and run on a machine with no ffmpeg.
* **This section's own fast tier.** Every test about *what assembly decides* — trims, cut points,
  ladder rungs, ambience gains — runs against this, which is why the unmarked tier needs no
  encoder at all.

**A fake that is easier than reality is a lie nine sections inherit** (`CLAUDE.md`). So this one
keeps the behaviours a caller could get wrong:

* `concat` writes a real file whose bytes are derived from its inputs, so a caller that ignores
  the returned path or reuses a stale one fails here rather than in production.
* `extract_last_frame` and `extract_first_frame` return *different* content for the same clip. A
  fake returning one placeholder for both would let the chaining bug this whole system is built
  around — anchoring clip N+1 on the wrong frame — pass every test.
* `ladder` refuses to up-scale, exactly as the real one does.
* Every method raises on a missing input, because "the file wasn't there" is the single most
  common real failure and a fake that shrugs at it teaches callers not to handle it.
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass, field
from pathlib import Path

from pfs_contracts.domain import Rendition
from pfs_contracts.domain.values import ClipCut

from .ladder import LADDER, Rung, rungs_for
from .timeline import Timeline, timeline_from_cuts

#: Stand-in for a decoded still. Not a valid PNG on purpose: a fake that emits a real image
#: invites a test to decode it, and then the fake's pixel content becomes a contract.
FAKE_FRAME_MAGIC = b"PFS-FAKE-FRAME\n"


@dataclass
class FakeEncoder:
    """An `Encoder` that writes deterministic placeholder files.

    `calls` records every invocation in order. That is what lets the orchestrator's tests assert
    *"exactly one concat, after every segment was released"* without a video file existing.
    """

    #: Frames each fake clip is pretended to be. Used by `ladder` and by callers that need a
    #: plausible duration without probing.
    frames_per_clip: int = 120
    #: Height the fake master claims, so `ladder`'s no-up-scale rule is exercisable.
    master_height: int = 1440
    calls: list[tuple[str, tuple[str, ...]]] = field(default_factory=list)
    #: Cut lists passed to `assemble_cuts`, in order. What lets a caller's *trim decisions* be
    #: asserted with no encoder present — the reason the richer protocol exists at all.
    cut_lists: list[tuple[ClipCut, ...]] = field(default_factory=list)

    # ---------------------------------------------------------------- Encoder protocol

    def concat(self, clips: list[Path], audio: Path | None, dest: Path) -> Path:
        if not clips:
            raise ValueError("concat needs at least one clip")
        for clip in clips:
            _require(Path(clip))
        if audio is not None:
            _require(Path(audio))
        self.calls.append(("concat", tuple(str(c) for c in clips)))
        dest = Path(dest)
        dest.parent.mkdir(parents=True, exist_ok=True)
        manifest = {
            "kind": "fake-film",
            "clips": [str(c) for c in clips],
            "audio": str(audio) if audio else None,
        }
        dest.write_bytes(json.dumps(manifest, sort_keys=True).encode())
        return dest

    def ladder(self, master: Path) -> list[Rendition]:
        _require(Path(master))
        self.calls.append(("ladder", (str(master),)))
        out: list[Rendition] = []
        for rung in rungs_for(self.master_height, LADDER):
            path = Path(master).with_name(f"{Path(master).stem}_{rung.label}.mp4")
            path.write_bytes(f"fake-{rung.label}".encode())
            out.append(
                Rendition(
                    resolution=f"{_width_for(rung)}x{rung.height}",
                    bitrate_kbps=rung.bitrate_kbps,
                    codec="h264",
                    path=str(path),
                )
            )
        return out

    def extract_last_frame(self, video: Path, dest: Path) -> Path:
        return self._frame(video, dest, "last")

    def extract_first_frame(self, video: Path, dest: Path) -> Path:
        return self._frame(video, dest, "first")

    # ---------------------------------------------------------------- FilmAssembler protocol

    def assemble_cuts(
        self, cuts: list[ClipCut], audio: Path | None, dest: Path, *, fps: int
    ) -> Path:
        """Satisfies `FilmAssembler`, offline.

        Resolves `length=None` from `frames_per_clip` instead of decoding, which is the only place
        this fake is allowed to be easier than the real encoder — and it is still the same
        conversion (`timeline_from_cuts`), so a caller's trim arithmetic is exercised for real.
        """
        if not cuts:
            raise ValueError("assemble_cuts needs at least one cut")
        for cut in cuts:
            _require(Path(cut.source))
        timeline = timeline_from_cuts(
            cuts, fps=fps, audio=audio, resolve_length=lambda _: self.frames_per_clip
        )
        self.cut_lists.append(tuple(cuts))
        return self.assemble(timeline, dest)

    # ---------------------------------------------------------------- assembly parity

    def assemble(self, timeline: Timeline, dest: Path, **_: object) -> Path:
        """Mirror of the real encoder's entry point, for callers that hold a fake.

        Writes the timeline's arithmetic rather than a film, so a test can assert the film *would
        have been* 4215 frames without an encoder.
        """
        self.calls.append(("assemble", tuple(i.name for i in timeline.items)))
        dest = Path(dest)
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_text(
            json.dumps(
                {
                    "kind": "fake-film",
                    "fps": timeline.fps,
                    "total_frames": timeline.total_frames,
                    "cut_frames": list(timeline.cut_frames),
                    "items": [
                        {"source": str(i.source), "src_in": i.src_in, "length": i.length}
                        for i in timeline.items
                    ],
                },
                indent=1,
            )
        )
        return dest

    def _frame(self, video: Path, dest: Path, which: str) -> Path:
        _require(Path(video))
        self.calls.append((f"extract_{which}_frame", (str(video),)))
        dest = Path(dest)
        dest.parent.mkdir(parents=True, exist_ok=True)
        digest = hashlib.sha256(f"{which}:{Path(video).name}".encode()).hexdigest()
        dest.write_bytes(FAKE_FRAME_MAGIC + digest.encode())
        return dest


def _width_for(rung: Rung) -> int:
    """16:9 width for a rung, rounded to even. The fake claims a shape rather than measuring
    one, but it claims a *consistent* one so a caller parsing `resolution` is not surprised."""
    width = round(rung.height * 16 / 9)
    return width if width % 2 == 0 else width + 1


def _require(path: Path) -> None:
    if not path.exists():
        raise FileNotFoundError(f"fake encoder: input does not exist: {path}")
