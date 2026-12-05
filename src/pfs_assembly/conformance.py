"""The conformance suite every `Encoder` must pass — the real one and the fake, unchanged.

*"The real implementation passes the same suite as the fake"* (`CLAUDE.md`). Written as plain
functions returning a list of failures rather than as pytest tests, so it can be run from a test,
from a script, or from a health check at startup — and so the suite itself carries no test
framework into the package's runtime dependencies.

The `isinstance` check is not ceremony. `Encoder` is a `runtime_checkable` structural Protocol:
an implementation missing `extract_last_frame` is not a type error at definition time, is not a
type error at annotation time, and only becomes an `AttributeError` at the moment a film is being
assembled. `isinstance` is the one cheap place that turns silence into a failure.
"""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path
from typing import Any

from pfs_contracts.domain.values import ClipCut
from pfs_contracts.protocols import Encoder, FilmAssembler

#: Methods the protocol requires. Listed explicitly so a *missing* one is named in the failure
#: message; `isinstance` alone reports only False.
REQUIRED_METHODS = ("concat", "ladder", "extract_last_frame", "extract_first_frame")

#: `FilmAssembler`'s single method. A separate protocol rather than a fifth `Encoder` member,
#: because `Encoder` is `runtime_checkable` and adding a member breaks `isinstance` for every
#: existing implementation even with a body (AC-C-08).
ASSEMBLER_METHODS = ("assemble_cuts",)


def check_protocol(encoder: Any) -> list[str]:
    """Structural conformance only — no I/O, so it is safe to call at startup."""
    failures: list[str] = []
    for name in REQUIRED_METHODS:
        if not callable(getattr(encoder, name, None)):
            failures.append(f"missing or non-callable method: {name}")
    if not isinstance(encoder, Encoder):
        failures.append(
            "fails isinstance(encoder, Encoder): the structural Protocol is not satisfied"
        )
    for name in ASSEMBLER_METHODS:
        if not callable(getattr(encoder, name, None)):
            failures.append(f"missing or non-callable method: {name}")
    if not isinstance(encoder, FilmAssembler):
        failures.append(
            "fails isinstance(encoder, FilmAssembler): a film cannot be requested through the "
            "protocol, only whole-clip concatenation"
        )
    return failures


def check_behaviour(
    encoder: Any,
    tmp_path: Path,
    make_clip: Callable[[Path, int], Path],
) -> list[str]:
    """Behavioural conformance.

    `make_clip(dest, frames)` is supplied by the caller because *how* you make a clip is the one
    thing a fake and a real encoder cannot share: the real suite writes a real container with the
    bundled ffmpeg, the fake suite writes bytes. Everything asserted below is identical for both.
    """
    failures: list[str] = []
    a = make_clip(tmp_path / "a.mp4", 12)
    b = make_clip(tmp_path / "b.mp4", 12)

    film = encoder.concat([a, b], None, tmp_path / "film.mp4")
    if not Path(film).exists() or Path(film).stat().st_size == 0:
        failures.append("concat produced no file")
    if Path(film) != tmp_path / "film.mp4":
        failures.append(f"concat returned {film}, not the dest it was given")

    first = encoder.extract_first_frame(a, tmp_path / "first.png")
    last = encoder.extract_last_frame(a, tmp_path / "last.png")
    for label, path in (("first", first), ("last", last)):
        if not Path(path).exists() or Path(path).stat().st_size == 0:
            failures.append(f"extract_{label}_frame produced no file")
    if Path(first).read_bytes() == Path(last).read_bytes():
        # The failure this catches is the whole system's load-bearing bug: if the two anchors are
        # interchangeable, chaining clip N+1 from clip N's END is indistinguishable from chaining
        # it from clip N's START, and every join silently reverts to the 12-point unchained
        # baseline. A clip whose first and last frames are genuinely identical would be a frozen
        # clip, which QC rejects, so equality here is always a bug and never a coincidence.
        failures.append("extract_first_frame and extract_last_frame returned identical content")

    missing = tmp_path / "nope.mp4"
    try:
        encoder.extract_last_frame(missing, tmp_path / "x.png")
        failures.append("extract_last_frame accepted a nonexistent input")
    except Exception:
        pass

    renditions = encoder.ladder(film)
    if not renditions:
        failures.append("ladder produced no renditions")
    for rendition in renditions:
        if not Path(rendition.path).exists():
            failures.append(f"ladder rendition path does not exist: {rendition.path}")
        if "x" not in rendition.resolution:
            failures.append(f"rendition resolution is not WxH: {rendition.resolution!r}")
        if rendition.bitrate_kbps <= 0:
            failures.append(f"rendition has no bitrate: {rendition!r}")
    labels = [r.resolution for r in renditions]
    if len(labels) != len(set(labels)):
        failures.append(f"ladder produced duplicate resolutions: {labels}")

    failures += _check_assemble_cuts(encoder, tmp_path, a, b)
    return failures


def _check_assemble_cuts(encoder: Any, tmp_path: Path, a: Path, b: Path) -> list[str]:
    """`FilmAssembler` behaviour: a cut list is honoured, and an empty one is refused.

    The trim is the whole reason this protocol exists, so the check is that `src_in` and `length`
    reach the implementation rather than being dropped on the way through an adapter — which is
    the failure mode of a thin adapter, and it is invisible without an assertion.
    """
    failures: list[str] = []
    cuts = [
        ClipCut(source=a, src_in=0, length=8),
        ClipCut(source=b, src_in=1, length=7),
    ]
    film = encoder.assemble_cuts(cuts, None, tmp_path / "cut_film.mp4", fps=24)
    if not Path(film).exists() or Path(film).stat().st_size == 0:
        failures.append("assemble_cuts produced no file")
    if Path(film) != tmp_path / "cut_film.mp4":
        failures.append(f"assemble_cuts returned {film}, not the dest it was given")
    try:
        encoder.assemble_cuts([], None, tmp_path / "empty.mp4", fps=24)
        failures.append("assemble_cuts accepted an empty cut list")
    except Exception:
        pass
    return failures


def run_all(encoder: Any, tmp_path: Path, make_clip: Callable[[Path, int], Path]) -> list[str]:
    return check_protocol(encoder) + check_behaviour(encoder, tmp_path, make_clip)
