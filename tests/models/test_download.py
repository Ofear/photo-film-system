"""Chunked resumable download: the hang at exactly 262144 bytes.

The failure, verbatim: an un-timed-out `urlretrieve` hung forever at 262144 bytes after a
brief network drop, while the task had **already succeeded** server-side.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from pfs_contracts.conformance import minimal_clip_spec
from pfs_contracts.domain.enums import FailureKind
from pfs_contracts.domain.errors import REFETCH_NOT_REGENERATE, DownloadStalled
from pfs_contracts.fakes import Behaviour, FakeVideoModel
from pfs_models import MiniMaxH3Adapter
from pfs_models.minimax import (
    DownloadPolicy,
    RecordedTransport,
    download_resumable,
    fetch_via_model,
)

HANG_AT = 262144
BODY = bytes(range(256)) * 4096  # 1 MiB, so the hang lands mid-file


def test_a_hang_resumes_from_the_exact_byte_it_stopped_at(tmp_path: Path) -> None:
    transport = RecordedTransport(payload=BODY, hang_at=HANG_AT, hang_times=1)
    dest = tmp_path / "clip.mp4"

    result = download_resumable(transport, "https://cdn/clip.mp4", dest)

    assert dest.read_bytes() == BODY
    assert result.attempts == 2
    # The second attempt asked for the remainder, not the whole file again.
    assert transport.stream_starts == [0, HANG_AT]
    assert result.resumed_from == (0, HANG_AT)


def test_bytes_already_secured_are_never_re_downloaded(tmp_path: Path) -> None:
    """Re-downloading is free but regenerating is not: under attempt-based billing the user
    would pay twice for a clip that already exists server-side."""
    transport = RecordedTransport(payload=BODY, fail_after=[HANG_AT, 4096, 4096])
    dest = tmp_path / "clip.mp4"
    result = download_resumable(transport, "https://cdn/clip.mp4", dest)

    assert dest.read_bytes() == BODY
    # Each attempt picks up exactly where the previous one died — no byte is fetched twice.
    assert transport.stream_starts == [0, HANG_AT, HANG_AT + 4096, HANG_AT + 8192]
    assert result.attempts == 4


def test_a_partial_file_survives_a_failure_so_the_next_attempt_resumes(tmp_path: Path) -> None:
    transport = RecordedTransport(payload=BODY, fail_after=[HANG_AT, 0])
    dest = tmp_path / "clip.mp4"

    with pytest.raises(DownloadStalled, match="no further progress") as exc:
        download_resumable(
            transport, "https://cdn/clip.mp4", dest, policy=DownloadPolicy(max_attempts=4)
        )

    assert f"stalled at {HANG_AT} bytes" in str(exc.value)
    assert not dest.exists(), "an incomplete download must not masquerade as the finished file"
    # The secured bytes are still on disk, so a later retry resumes rather than starting over.
    assert dest.with_name("clip.mp4.part").stat().st_size == HANG_AT


def test_a_dead_transfer_fails_loudly_rather_than_retrying_forever(tmp_path: Path) -> None:
    """A transfer that never delivers a byte must end as a named failure, not a hang."""
    transport = RecordedTransport(payload=BODY, fail_after=[0, 0, 0])
    dest = tmp_path / "clip.mp4"

    with pytest.raises(DownloadStalled, match="failed after 3 attempts") as exc:
        download_resumable(
            transport, "https://cdn/clip.mp4", dest, policy=DownloadPolicy(max_attempts=3)
        )
    assert "0 bytes secured" in str(exc.value)
    assert "regenerated" in str(exc.value)


def test_a_server_that_ignores_range_restarts_cleanly(tmp_path: Path) -> None:
    """Appending to a partial file when the server replied with the whole body would corrupt
    it, so that case restarts from zero instead."""

    class IgnoresRange(RecordedTransport):
        def get_stream(self, url, headers, *, start, timeout_s):  # type: ignore[no-untyped-def]
            self.stream_starts.append(start)
            if start:
                from pfs_models.minimax.transport import TransportError

                raise TransportError("range ignored", status=200)
            return self._stream(0)

    transport = IgnoresRange(payload=BODY, hang_at=HANG_AT, hang_times=1)
    dest = tmp_path / "clip.mp4"
    result = download_resumable(transport, "https://cdn/clip.mp4", dest)

    assert dest.read_bytes() == BODY
    assert transport.stream_starts == [0, HANG_AT, 0]
    assert result.attempts == 3


def test_the_adapter_fetches_through_the_resumable_path(tmp_path: Path) -> None:
    transport = RecordedTransport(payload=BODY, hang_at=HANG_AT, hang_times=1)
    adapter = MiniMaxH3Adapter(api_key="not-a-real-key", transport=transport)
    ref = adapter.submit(minimal_clip_spec(tmp_path))
    for _ in range(3):
        state = adapter.poll(ref)
        if state.is_terminal:
            break

    out = adapter.fetch(ref, tmp_path / "out" / "clip.mp4")
    assert out.read_bytes() == BODY
    assert transport.stream_starts == [0, HANG_AT]


def test_fetching_before_success_is_refused(tmp_path: Path) -> None:
    from pfs_models.errors import ProviderContractError

    transport = RecordedTransport(default_statuses=["running"])
    adapter = MiniMaxH3Adapter(api_key="not-a-real-key", transport=transport)
    ref = adapter.submit(minimal_clip_spec(tmp_path))
    with pytest.raises(ProviderContractError, match="no output url"):
        adapter.fetch(ref, tmp_path / "clip.mp4")


def test_a_download_failure_is_classified_as_refetch_never_regenerate(tmp_path: Path) -> None:
    """`kind = DOWNLOAD` is the one FailureKind whose `vendor_charged` is True: the video exists
    and has been billed. Misfiling it as an API error triggers a regeneration and charges the
    user a second time for a clip they already own."""
    transport = RecordedTransport(payload=BODY, fail_after=[0, 0])
    with pytest.raises(DownloadStalled) as exc:
        download_resumable(
            transport, "https://cdn/clip.mp4", tmp_path / "clip.mp4",
            policy=DownloadPolicy(max_attempts=2),
        )
    assert exc.value.kind is FailureKind.DOWNLOAD
    assert exc.value.kind in REFETCH_NOT_REGENERATE
    assert exc.value.vendor_charged is True


def test_a_download_failure_is_still_a_timeout_error(tmp_path: Path) -> None:
    """Load-bearing and permanent: `fetch_via_model` catches `TimeoutError`, and a download that
    stops being recognised as one escapes its handler instead of triggering the re-fetch."""
    assert issubclass(DownloadStalled, TimeoutError)
    transport = RecordedTransport(payload=BODY, fail_after=[0, 0])
    with pytest.raises(TimeoutError):
        download_resumable(
            transport, "https://cdn/clip.mp4", tmp_path / "clip.mp4",
            policy=DownloadPolicy(max_attempts=2),
        )


def test_the_fakes_download_hang_never_escalates_to_a_regeneration(tmp_path: Path) -> None:
    """`FakeVideoModel(behaviour=DOWNLOAD_HANG)` raises the same class of error the live CDN
    did. It must end as a named download failure, and `submit` must not be called again — the
    vendor has already billed this generation."""
    model = FakeVideoModel(behaviour=Behaviour.DOWNLOAD_HANG)
    ref = model.submit(minimal_clip_spec(tmp_path))
    submitted_before = len(model.submitted)

    with pytest.raises(DownloadStalled, match="must not be regenerated"):
        fetch_via_model(model, ref, tmp_path / "clip.mp4", policy=DownloadPolicy(max_attempts=3))

    assert len(model.submitted) == submitted_before


def test_fetch_via_model_returns_the_path_on_success(tmp_path: Path) -> None:
    model = FakeVideoModel()
    ref = model.submit(minimal_clip_spec(tmp_path))
    dest = tmp_path / "ok.mp4"
    assert fetch_via_model(model, ref, dest) == dest
    assert dest.exists()
