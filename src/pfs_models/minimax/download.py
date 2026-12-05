"""Chunked, resumable download.

The failure this exists for, verbatim from the reference project's error log: *"Let
`urlretrieve` run without a timeout. It hung forever at exactly 262144 bytes after a brief
network drop — while the task had already succeeded server-side. Re-fetch in chunks; don't
regenerate."*

Three properties follow, and each is tested:

1. **Every read has a timeout.** A hang must become an error.
2. **Bytes already on disk are kept.** Progress is written to a `.part` file and the retry
   resumes from its size with an HTTP range request. Under attempt-based billing
   (`docs/06 §5.2`) the video already exists server-side, so re-downloading is free but
   regenerating is not — the user would pay twice for one clip.
3. **Give up loudly.** After `max_attempts` the failure is `DownloadStalled` — never a silent
   partial file. The `.part` is left in place so the next attempt still resumes, and `dest` is
   only created once the download is complete.

`DownloadStalled` comes from the contract and carries `kind = FailureKind.DOWNLOAD`, which is
in `REFETCH_NOT_REGENERATE` and is the one `FailureKind` whose `vendor_charged` is True: the
video exists and has been billed. It is also a `TimeoutError`, deliberately and permanently —
a download that stops being recognised as a timeout escapes its handler and surfaces as an
unhandled error instead of triggering the re-fetch.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from pfs_contracts.domain.errors import DownloadStalled
from pfs_contracts.domain.values import TaskRef
from pfs_contracts.protocols import VideoModel

from ..secrets import redact_url
from .transport import DEFAULT_TIMEOUT_S, HttpTransport, TransportError


@dataclass(frozen=True)
class DownloadPolicy:
    #: Read timeout per chunk. Deliberately short: the point is that a hang becomes an error.
    read_timeout_s: float = DEFAULT_TIMEOUT_S
    max_attempts: int = 5
    #: Resume only while progress is being made. Five attempts that each secure zero further
    #: bytes is a dead transfer, not a slow one.
    require_progress: bool = True


@dataclass
class DownloadResult:
    path: Path
    bytes_written: int
    attempts: int
    resumed_from: tuple[int, ...]


def download_resumable(
    transport: HttpTransport,
    url: str,
    dest: Path,
    *,
    headers: dict[str, str] | None = None,
    policy: DownloadPolicy | None = None,
) -> DownloadResult:
    """Fetch `url` into `dest`, resuming from a partial file if one is present."""
    policy = policy or DownloadPolicy()
    dest.parent.mkdir(parents=True, exist_ok=True)
    part = dest.with_name(dest.name + ".part")
    resumed_from: list[int] = []
    last_error: Exception | None = None

    for attempt in range(1, policy.max_attempts + 1):
        start = part.stat().st_size if part.exists() else 0
        resumed_from.append(start)
        try:
            written = _stream_into(transport, url, part, headers or {}, start, policy)
        except TransportError as exc:
            last_error = exc
            if exc.status == 200 and start:
                # The server ignored our Range header and started again from byte zero.
                # Appending would corrupt the file, so discard and restart cleanly.
                part.unlink(missing_ok=True)
                continue
            secured = part.stat().st_size if part.exists() else 0
            if policy.require_progress and secured <= start and start > 0:
                raise DownloadStalled(
                    f"download of {redact_url(url)} stalled at {secured} bytes with no further "
                    f"progress after {attempt} attempts: {exc}"
                ) from exc
            continue

        part.replace(dest)
        return DownloadResult(
            path=dest,
            bytes_written=written,
            attempts=attempt,
            resumed_from=tuple(resumed_from),
        )

    secured = part.stat().st_size if part.exists() else 0
    raise DownloadStalled(
        f"download of {redact_url(url)} failed after {policy.max_attempts} attempts "
        f"({secured} bytes secured; the generation already succeeded server-side, so this "
        f"must be retried rather than regenerated): {last_error}"
    )


def _stream_into(
    transport: HttpTransport,
    url: str,
    part: Path,
    headers: dict[str, str],
    start: int,
    policy: DownloadPolicy,
) -> int:
    """Append the stream to `part`, flushing as it goes.

    Appending rather than buffering is what makes the resume work: whatever arrived before
    the hang is already durable on disk when the exception unwinds.
    """
    mode = "ab" if start else "wb"
    stream = transport.get_stream(url, headers, start=start, timeout_s=policy.read_timeout_s)
    with part.open(mode) as handle:
        for chunk in stream:
            handle.write(chunk)
            handle.flush()
    return part.stat().st_size


def fetch_via_model(
    model: VideoModel,
    ref: TaskRef,
    dest: Path,
    *,
    policy: DownloadPolicy | None = None,
) -> Path:
    """Call `VideoModel.fetch()` with retries, for callers that only hold the protocol.

    Works against any `VideoModel`, real or fake, which is the point: `FakeVideoModel`'s
    DOWNLOAD_HANG behaviour raises the same class of error the live CDN did, so the
    orchestrator's retry path can be exercised with no network and no key.

    A hang must NEVER escalate to a resubmission. The task has already succeeded and the
    vendor has already billed it, so regenerating charges the user a second time for a clip
    they already own (`docs/06 §5.2`).
    """
    policy = policy or DownloadPolicy()
    last_error: Exception | None = None
    for attempt in range(1, policy.max_attempts + 1):
        try:
            return model.fetch(ref, dest)
        except (TimeoutError, OSError, TransportError) as exc:
            last_error = exc
            secured = dest.stat().st_size if dest.exists() else 0
            if attempt == policy.max_attempts:
                raise DownloadStalled(
                    f"fetch failed after {attempt} attempts and must not be regenerated — the "
                    f"generation already succeeded server-side ({secured} bytes secured): {exc}"
                ) from exc
    raise DownloadStalled(  # pragma: no cover - loop always returns or raises
        f"fetch failed: {last_error}"
    )


__all__ = [
    "DownloadPolicy",
    "DownloadResult",
    "download_resumable",
    "fetch_via_model",
]
