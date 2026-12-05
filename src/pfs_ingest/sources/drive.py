"""Google Drive pull.

No live OAuth anywhere in this module, and that is a design choice rather than a testing
shortcut: HTTP and the token dance sit behind `DriveTransport` and `TokenProvider`, so the
pull logic — pagination, mime filtering, size caps, checksum verification, read-only scope
enforcement — is testable offline and identical against the real API.

Time is injected. Token expiry is the one piece of this that genuinely depends on a clock,
and a test that depends on wall-clock time is a test that fails at midnight.
"""

from __future__ import annotations

import hashlib
import time
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field
from typing import Protocol, runtime_checkable

from ..errors import DriveAuthError, DriveTransportError, ImageTooLarge, IngestError
from ..fingerprint import sha256_hex
from ..models import Frozen, RawAsset
from ..normalize import NormalizeConfig

#: The only scope this pull needs. Asking for write access to someone's Drive to read photos
#: out of it is the kind of over-broad consent `docs/05` exists to prevent.
DRIVE_READONLY_SCOPE = "https://www.googleapis.com/auth/drive.readonly"

#: Mime types accepted from Drive. Drive folders contain everything; the reference drop had a
#: video and an mp3 sitting next to the photos.
DEFAULT_MIME_ALLOWLIST: frozenset[str] = frozenset(
    {"image/jpeg", "image/png", "image/webp", "image/heic", "image/heif", "image/tiff"}
)


class OAuthToken(Frozen):
    """A bearer token. Nothing here is ever logged — `access_token` is a credential."""

    access_token: str
    expires_at_s: float
    scopes: tuple[str, ...] = (DRIVE_READONLY_SCOPE,)

    def is_valid(self, now_s: float, *, leeway_s: float = 60.0) -> bool:
        """Valid with a leeway, so a token that expires mid-pull is refreshed before it
        fails halfway through a 148-photo folder."""
        return bool(self.access_token) and self.expires_at_s - leeway_s > now_s

    def __repr__(self) -> str:  # pragma: no cover - defensive against accidental logging
        return f"OAuthToken(expires_at_s={self.expires_at_s}, scopes={self.scopes})"


@runtime_checkable
class TokenProvider(Protocol):
    def token(self) -> OAuthToken: ...


@dataclass
class StaticTokenProvider:
    """A token plus an optional refresher.

    `refresher` stands in for the OAuth refresh-token exchange. With none supplied, an expired
    token is an error rather than a silent no-op, because a pull that quietly returns zero
    photos looks identical to an empty folder.
    """

    current: OAuthToken
    refresher: Callable[[OAuthToken], OAuthToken] | None = None
    refreshes: int = 0

    def token(self) -> OAuthToken:
        return self.current

    def refresh(self) -> OAuthToken:
        if self.refresher is None:
            raise DriveAuthError("access token expired and no refresh is configured")
        self.current = self.refresher(self.current)
        self.refreshes += 1
        return self.current


class DriveAsset(Frozen):
    """One Drive file's metadata, named as the Drive API names it."""

    file_id: str
    name: str
    mime_type: str
    size_bytes: int = 0
    md5_checksum: str = ""


class DriveListing(Frozen):
    files: tuple[DriveAsset, ...] = ()
    next_page_token: str | None = None


@runtime_checkable
class DriveTransport(Protocol):
    """The HTTP surface, and nothing else."""

    def list_files(
        self, folder_id: str, token: OAuthToken, *, page_token: str | None = None
    ) -> DriveListing: ...

    def download(self, file_id: str, token: OAuthToken) -> bytes: ...


@dataclass
class GoogleDriveSource:
    """Pulls a Drive folder into `RawAsset`s.

    Skips rather than raises on a per-file problem, recording the reason: one oversized file
    must not cost the other 147.
    """

    transport: DriveTransport
    tokens: TokenProvider
    config: NormalizeConfig = field(default_factory=NormalizeConfig)
    mime_allowlist: frozenset[str] = DEFAULT_MIME_ALLOWLIST
    clock: Callable[[], float] = time.time
    max_pages: int = 100
    skipped: list[tuple[str, str]] = field(default_factory=list)

    def access_token(self) -> OAuthToken:
        """A valid, correctly-scoped token, refreshing once if the current one has expired."""
        token = self.tokens.token()
        if not token.is_valid(self.clock()):
            refresh = getattr(self.tokens, "refresh", None)
            if refresh is None:
                raise DriveAuthError("access token expired and provider cannot refresh")
            token = refresh()
            if not token.is_valid(self.clock()):
                raise DriveAuthError("refreshed token is still expired")
        if DRIVE_READONLY_SCOPE not in token.scopes:
            raise DriveAuthError(f"token lacks {DRIVE_READONLY_SCOPE}; scopes={token.scopes}")
        return token

    def list_all(self, folder_id: str) -> list[DriveAsset]:
        """Every file in the folder, following pagination.

        `max_pages` is a hard stop: a transport that always returns a `next_page_token` is a
        bug, and an unbounded loop against a paid API is a bill.
        """
        token = self.access_token()
        out: list[DriveAsset] = []
        page: str | None = None
        for _ in range(self.max_pages):
            listing = self.transport.list_files(folder_id, token, page_token=page)
            out.extend(listing.files)
            page = listing.next_page_token
            if not page:
                return out
        raise DriveTransportError(f"folder {folder_id} exceeded {self.max_pages} pages")

    def pull(self, folder_id: str) -> Iterator[RawAsset]:
        """Yield every usable image in the folder."""
        for meta in self.list_all(folder_id):
            try:
                yield self.fetch(meta)
            except IngestError as exc:
                self.skipped.append((meta.name, str(exc)))

    def fetch(self, meta: DriveAsset) -> RawAsset:
        """Download and verify one file. Raises for anything unusable."""
        if meta.mime_type not in self.mime_allowlist:
            raise DriveTransportError(
                f"{meta.name}: mime {meta.mime_type} is not an accepted image"
            )
        if meta.size_bytes and meta.size_bytes > self.config.max_payload_bytes:
            raise ImageTooLarge(
                f"{meta.name}: {meta.size_bytes} bytes exceeds cap {self.config.max_payload_bytes}"
            )
        data = self.transport.download(meta.file_id, self.access_token())
        if len(data) > self.config.max_payload_bytes:
            raise ImageTooLarge(f"{meta.name}: {len(data)} bytes exceeds cap after download")
        if meta.md5_checksum:
            actual = hashlib.md5(data, usedforsecurity=False).hexdigest()
            if actual != meta.md5_checksum:
                raise DriveTransportError(
                    f"{meta.name}: md5 {actual} does not match Drive's {meta.md5_checksum}"
                )
        return RawAsset(
            filename=meta.name,
            sha256=sha256_hex(data),
            data=data,
            source=f"drive:{meta.file_id}",
        )
