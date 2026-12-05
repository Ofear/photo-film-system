"""The real transport. Imported only when a live call is actually intended.

Every timeout here is explicit and non-optional. The reference project's single worst
operational failure was a download left without one: it hung forever at exactly 262144 bytes
after a brief network drop, while the generation had **already succeeded** server-side. An
un-timed-out read is not a slow read, it is a hang, and a hang in a serial chain stops the
whole film.

This module is deliberately untested against the live API in this section: there is no key
here, and live tests are a separate, later step. Everything else is developed against
`RecordedTransport`.
"""

from __future__ import annotations

import json
from collections.abc import Iterator
from dataclasses import dataclass, field
from typing import Any

from ..secrets import redact_url
from .transport import DEFAULT_TIMEOUT_S, TransportError


@dataclass
class HttpxTransport:
    """`HttpTransport` backed by `httpx`.

    `read_timeout_s` is separate from the request timeout: a generation POST can legitimately
    take a while to answer, whereas a stalled *read* mid-download must fail fast so the
    resumable downloader can re-request the remainder from where it stopped.
    """

    read_timeout_s: float = 60.0
    connect_timeout_s: float = 10.0
    _client: Any = field(default=None, repr=False)

    def _get_client(self) -> Any:
        if self._client is None:
            import httpx

            self._client = httpx.Client(
                timeout=httpx.Timeout(
                    DEFAULT_TIMEOUT_S,
                    connect=self.connect_timeout_s,
                    read=self.read_timeout_s,
                )
            )
        return self._client

    def close(self) -> None:
        if self._client is not None:
            self._client.close()
            self._client = None

    # ------------------------------------------------------------------ #

    def post_json(
        self, url: str, body: dict[str, Any], headers: dict[str, str], *, timeout_s: float
    ) -> dict[str, Any]:
        import httpx

        try:
            response = self._get_client().post(url, json=body, headers=headers, timeout=timeout_s)
        except httpx.HTTPError as exc:  # pragma: no cover - needs a live socket
            raise TransportError(f"POST {redact_url(url)} failed: {exc}") from exc
        return self._decode(response, url)

    def get_json(
        self, url: str, headers: dict[str, str], *, timeout_s: float
    ) -> dict[str, Any]:
        import httpx

        try:
            response = self._get_client().get(url, headers=headers, timeout=timeout_s)
        except httpx.HTTPError as exc:  # pragma: no cover - needs a live socket
            raise TransportError(f"GET {redact_url(url)} failed: {exc}") from exc
        return self._decode(response, url)

    def get_stream(
        self, url: str, headers: dict[str, str], *, start: int, timeout_s: float
    ) -> Iterator[bytes]:
        """Stream from `start`, using an HTTP range request so a resume costs no re-download.

        If the server ignores `Range` and replies 200 with the whole body, yielding from
        `start` would corrupt the file — so that case is reported rather than papered over,
        and the caller restarts from zero.
        """
        import httpx

        request_headers = dict(headers)
        if start:
            request_headers["Range"] = f"bytes={start}-"
        try:
            with self._get_client().stream(
                "GET", url, headers=request_headers, timeout=timeout_s
            ) as response:
                if start and response.status_code == 200:
                    raise TransportError(
                        f"range request from byte {start} was ignored (HTTP 200); "
                        "restart the download from zero",
                        status=200,
                    )
                if response.status_code >= 400:
                    raise TransportError(
                        f"GET {redact_url(url)} -> HTTP {response.status_code}",
                        status=response.status_code,
                    )
                yield from response.iter_bytes()
        except httpx.HTTPError as exc:  # pragma: no cover - needs a live socket
            raise TransportError(f"stream from {redact_url(url)} failed: {exc}") from exc

    # ------------------------------------------------------------------ #

    @staticmethod
    def _decode(response: Any, url: str) -> dict[str, Any]:
        text = response.text
        if response.status_code >= 400:
            raise TransportError(
                f"{redact_url(url)} -> HTTP {response.status_code}",
                status=response.status_code,
                body=text,
            )
        try:
            decoded = json.loads(text)
        except json.JSONDecodeError as exc:
            raise TransportError(f"{redact_url(url)} returned non-JSON: {text[:200]!r}") from exc
        if not isinstance(decoded, dict):
            raise TransportError(
                f"{redact_url(url)} returned {type(decoded).__name__}, expected an object"
            )
        return decoded


__all__ = ["HttpxTransport"]
