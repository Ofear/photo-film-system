"""HTTP transport seam, and the recorded-HTTP fake the adapter is developed against.

The adapter never touches `httpx` directly. That is not architectural taste: this section
has **no API key**, so every test runs against `RecordedTransport`, whose canned bodies are
copied from the responses the reference project actually received (`prompt-scripts/h3gen.py`
and `batch_walk.py` read `task_id`, `task.status`, `task.updated_at` and
`task.content.url`). If the seam did not exist, the adapter could only be tested by not
testing it.

`get_stream` takes an explicit `start` offset because a download must be **resumable**: an
un-timed-out `urlretrieve` hung forever at exactly 262144 bytes while the task had already
succeeded server-side, and the fix is to re-request the remainder, not to regenerate.
"""

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import dataclass, field
from typing import Any, Protocol, runtime_checkable

DEFAULT_TIMEOUT_S = 30.0


class TransportError(RuntimeError):
    """Any transport-level failure. Carries the HTTP status when there was one."""

    def __init__(self, message: str, *, status: int | None = None, body: str = "") -> None:
        super().__init__(message)
        self.status = status
        self.body = body


@runtime_checkable
class HttpTransport(Protocol):
    def post_json(
        self, url: str, body: dict[str, Any], headers: dict[str, str], *, timeout_s: float
    ) -> dict[str, Any]: ...

    def get_json(
        self, url: str, headers: dict[str, str], *, timeout_s: float
    ) -> dict[str, Any]: ...

    def get_stream(
        self, url: str, headers: dict[str, str], *, start: int, timeout_s: float
    ) -> Iterator[bytes]: ...


# --------------------------------------------------------------------------- #
# Recorded fake
# --------------------------------------------------------------------------- #


@dataclass
class RecordedTask:
    """A scripted task lifecycle.

    `statuses` is consumed one entry per poll, so a test states the exact sequence it wants
    ("queued, running, running, succeeded") instead of depending on a poll counter.
    """

    task_id: str
    statuses: list[str]
    updated_at: list[str] = field(default_factory=list)
    output_url: str = "https://cdn.minimax.io/recorded/output.mp4"
    error: str | None = None
    progress: list[float | None] = field(default_factory=list)
    polls: int = 0

    def next_state(self) -> dict[str, Any]:
        index = min(self.polls, len(self.statuses) - 1)
        self.polls += 1
        stamp = (
            self.updated_at[min(index, len(self.updated_at) - 1)]
            if self.updated_at
            else f"2026-01-01T00:00:{index:02d}Z"
        )
        task: dict[str, Any] = {
            "task_id": self.task_id,
            "status": self.statuses[index],
            "updated_at": stamp,
        }
        if self.progress:
            task["progress"] = self.progress[min(index, len(self.progress) - 1)]
        if self.statuses[index] == "succeeded":
            task["content"] = {"url": self.output_url}
        if self.statuses[index] == "failed":
            task["error"] = self.error or "recorded failure"
        return task


@dataclass
class RecordedTransport:
    """Deterministic, offline stand-in for the MiniMax HTTP surface.

    Failure injection mirrors `pfs_contracts.fakes.Behaviour`, because a fake that is easier
    than reality is a lie every caller inherits:

      * `submit_status` — set to 402 to reproduce `insufficient_balance_error (1008)`,
        hit three times in the reference project.
      * `hang_at` — the download stops mid-stream after this many bytes on each of the
        first `hang_times` attempts, exactly as `urlretrieve` did at 262144.
    """

    payload: bytes = b"RECORDEDMP4" + b"\x00" * 1024
    tasks: dict[str, RecordedTask] = field(default_factory=dict)
    next_task_ids: list[str] = field(default_factory=lambda: ["recorded-task-1"])
    default_statuses: list[str] = field(
        default_factory=lambda: ["queued", "running", "succeeded"]
    )
    submit_status: int | None = None
    submit_error_body: str = (
        '{"base_resp":{"status_code":1008,"status_msg":"insufficient balance"}}'
    )
    hang_at: int | None = None
    hang_times: int = 1
    #: Per-attempt control, when `hang_at`'s absolute semantics are not what a test needs:
    #: entry N is how many bytes attempt N delivers *from where it started* before failing.
    #: `None` means that attempt completes. A 0 models a transfer that is making no progress
    #: at all, which must fail loudly rather than retry forever.
    fail_after: list[int | None] = field(default_factory=list)
    chunk_size: int = 65536

    posts: list[tuple[str, dict[str, Any]]] = field(default_factory=list)
    gets: list[str] = field(default_factory=list)
    stream_starts: list[int] = field(default_factory=list)
    _submits: int = 0
    _hangs: int = 0

    # -- protocol --------------------------------------------------------- #

    def post_json(
        self, url: str, body: dict[str, Any], headers: dict[str, str], *, timeout_s: float
    ) -> dict[str, Any]:
        self.posts.append((url, body))
        if url.endswith("/cancel"):
            return {"base_resp": {"status_code": 0, "status_msg": "success"}}
        if self.submit_status is not None:
            raise TransportError(
                f"HTTP {self.submit_status}", status=self.submit_status, body=self.submit_error_body
            )
        index = min(self._submits, len(self.next_task_ids) - 1)
        task_id = self.next_task_ids[index]
        self._submits += 1
        self.tasks.setdefault(task_id, RecordedTask(task_id, list(self.default_statuses)))
        return {"task_id": task_id, "base_resp": {"status_code": 0, "status_msg": "success"}}

    def get_json(
        self, url: str, headers: dict[str, str], *, timeout_s: float
    ) -> dict[str, Any]:
        self.gets.append(url)
        task_id = url.rstrip("/").rsplit("/", 1)[-1]
        try:
            task = self.tasks[task_id]
        except KeyError as exc:
            raise TransportError(f"HTTP 404 for task {task_id}", status=404) from exc
        return {"task": task.next_state(), "base_resp": {"status_code": 0}}

    def get_stream(
        self, url: str, headers: dict[str, str], *, start: int, timeout_s: float
    ) -> Iterator[bytes]:
        attempt = len(self.stream_starts)
        self.stream_starts.append(start)
        return self._stream(start, attempt)

    def _stream(self, start: int, attempt: int = 0) -> Iterator[bytes]:
        data = self.payload[start:]
        hang_after = None
        if attempt < len(self.fail_after):
            hang_after = self.fail_after[attempt]
        elif self.hang_at is not None and self._hangs < self.hang_times and start < self.hang_at:
            hang_after = self.hang_at - start
            self._hangs += 1
        sent = 0
        for offset in range(0, len(data), self.chunk_size):
            chunk = data[offset : offset + self.chunk_size]
            if hang_after is not None and sent + len(chunk) >= hang_after:
                remainder = hang_after - sent
                if remainder > 0:
                    yield chunk[:remainder]
                raise TransportError(
                    f"read timed out after {start + hang_after} bytes "
                    "(task already succeeded server-side)"
                )
            yield chunk
            sent += len(chunk)


__all__ = [
    "DEFAULT_TIMEOUT_S",
    "HttpTransport",
    "RecordedTask",
    "RecordedTransport",
    "TransportError",
]
