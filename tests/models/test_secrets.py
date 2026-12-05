"""Credentials must not be printable by accident.

The defect: `MiniMaxH3Adapter.api_key` was a plain `str` on a dataclass, so it was in the
generated `__repr__`. Any traceback frame, log line, debugger view or error report that
rendered the adapter printed the live key in cleartext — and the adapter is held by the
generation worker, the code most likely to raise and be logged.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import ClassVar

import pytest

from pfs_contracts.conformance import minimal_clip_spec
from pfs_models import MiniMaxH3Adapter, Secret
from pfs_models.minimax import RecordedTransport
from pfs_models.secrets import REDACTED, redact_url

#: Not a real credential — a canary string asserted absent from every rendering.
LIVE_KEY = "sk-live-do-not-print-3f9c2b7a"


def adapter(transport: RecordedTransport | None = None) -> MiniMaxH3Adapter:
    return MiniMaxH3Adapter(api_key=LIVE_KEY, transport=transport or RecordedTransport())


# --------------------------------------------------------------------------- #
# The regression this file exists for
# --------------------------------------------------------------------------- #


def test_the_key_does_not_appear_in_the_adapter_repr() -> None:
    assert LIVE_KEY not in repr(adapter())


def test_the_key_does_not_appear_in_str_or_format_either() -> None:
    """`repr=False` alone would fix only `repr()`. An f-string is just as common in a log line."""
    a = adapter()
    assert LIVE_KEY not in str(a)
    assert LIVE_KEY not in f"{a}"
    assert LIVE_KEY not in f"{a.api_key}"
    assert LIVE_KEY not in str(a.api_key)
    assert LIVE_KEY not in repr(a.api_key)
    assert LIVE_KEY not in f"{a.api_key:>40}"
    assert LIVE_KEY not in "{}".format(a.api_key)  # noqa: UP032 - the point is old-style formatting


def test_the_field_is_excluded_from_the_generated_repr() -> None:
    """Belt and braces: the wrapper redacts, and the dataclass field is out of `__repr__` too."""
    import dataclasses

    api_key_field = next(
        f for f in dataclasses.fields(MiniMaxH3Adapter) if f.name == "api_key"
    )
    assert api_key_field.repr is False


def test_a_traceback_that_renders_the_adapter_does_not_leak(tmp_path: Path) -> None:
    """The realistic path: something raises with the adapter in the message."""
    a = adapter()
    with pytest.raises(ValueError) as exc:
        raise ValueError(f"adapter blew up: {a!r} on {a}")
    assert LIVE_KEY not in str(exc.value)


def test_a_plain_string_is_wrapped_on_the_way_in(tmp_path: Path) -> None:
    """Callers must not have to know about `Secret` in order to be safe."""
    a = adapter()
    assert isinstance(a.api_key, Secret)
    assert a.api_key.reveal() == LIVE_KEY


def test_reveal_is_the_only_way_out_and_reaches_the_wire(tmp_path: Path) -> None:
    """Redaction must not break authentication — the header still carries the real key."""
    transport = RecordedTransport()

    class Capturing(RecordedTransport):
        seen: ClassVar[list[dict[str, str]]] = []

        def post_json(self, url, body, headers, *, timeout_s):  # type: ignore[no-untyped-def]
            Capturing.seen.append(dict(headers))
            return super().post_json(url, body, headers, timeout_s=timeout_s)

    capturing = Capturing()
    MiniMaxH3Adapter(api_key=LIVE_KEY, transport=capturing).submit(minimal_clip_spec(tmp_path))
    assert Capturing.seen[0]["Authorization"] == f"Bearer {LIVE_KEY}"
    assert transport.posts == []


def test_the_recorded_transport_never_retains_the_auth_header(tmp_path: Path) -> None:
    """The fake records requests so tests can assert on them, and a recorded fixture is the
    kind of thing that gets pasted into an issue. It must record the body, never the header."""
    transport = RecordedTransport()
    a = MiniMaxH3Adapter(api_key=LIVE_KEY, transport=transport)
    ref = a.submit(minimal_clip_spec(tmp_path))
    a.poll(ref)

    recorded = repr((transport.posts, transport.gets, transport.stream_starts))
    assert LIVE_KEY not in recorded
    assert "Authorization" not in recorded


def test_an_already_wrapped_secret_is_not_double_wrapped() -> None:
    a = MiniMaxH3Adapter(api_key=Secret(LIVE_KEY), transport=RecordedTransport())
    assert a.api_key.reveal() == LIVE_KEY


def test_the_key_is_not_serialisable_by_accident() -> None:
    """A structured log line that dumps the adapter's fields must fail loudly, not quietly
    emit the key."""
    with pytest.raises(TypeError):
        json.dumps({"api_key": adapter().api_key})


def test_secret_equality_and_truthiness_work_without_printing() -> None:
    assert Secret("a") == Secret("a")
    assert Secret("a") != Secret("b")
    assert Secret("a")
    assert not Secret("")
    assert not Secret("").is_present


# --------------------------------------------------------------------------- #
# Signed CDN URLs — found in the same sweep
# --------------------------------------------------------------------------- #


def test_a_signed_output_url_is_redacted_in_error_messages() -> None:
    """The provider's output URL is a signed link, so its query string is bearer-equivalent."""
    signed = "https://cdn.minimax.io/video/abc.mp4?token=SECRET_SIGNATURE&expires=1"
    assert redact_url(signed) == f"https://cdn.minimax.io/video/abc.mp4?{REDACTED}"
    assert "SECRET_SIGNATURE" not in redact_url(signed)


def test_a_download_failure_does_not_print_the_signature(tmp_path: Path) -> None:
    from pfs_contracts.domain.errors import DownloadStalled
    from pfs_models.minimax import DownloadPolicy, download_resumable

    signed = "https://cdn.minimax.io/video/abc.mp4?token=SECRET_SIGNATURE"
    transport = RecordedTransport(payload=b"x" * 4096, fail_after=[0, 0])

    with pytest.raises(DownloadStalled) as exc:
        download_resumable(
            transport, signed, tmp_path / "clip.mp4", policy=DownloadPolicy(max_attempts=2)
        )
    assert "SECRET_SIGNATURE" not in str(exc.value)
    assert "cdn.minimax.io/video/abc.mp4" in str(exc.value)


def test_an_unsigned_url_is_left_intact() -> None:
    assert redact_url("https://cdn/x.mp4") == "https://cdn/x.mp4"
