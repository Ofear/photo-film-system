"""Signed URLs.

Every media reference the API returns — thumbnails, clip previews, contact sheets, renders — is a
short-lived signed URL minted per response. Three reasons, all of them from the design set:

1. **Tenant isolation extends to bytes.** Storage is prefixed per tenant (`docs/03 §2`, `docs/03
   §4`); a signature scoped to a key inside the caller's prefix is the storage-side half of RLS.
2. **Nothing durable holds a credential.** Records store keys; URLs exist for `ttl_seconds`.
3. **The retention windows are real** (`docs/03 §2` — originals 30 days, rejected generations 14).
   A URL that outlives its object is a support ticket, so TTLs are short and expiry is explicit.

`Storage` (from `pfs_contracts.protocols`) already exposes `signed_url`, and the production path is
that method on a real backend. `HmacUrlSigner` is the local implementation for backends that do not
sign for us, and it verifies its own output so the property is tested rather than assumed.
"""

from __future__ import annotations

import hashlib
import hmac
from dataclasses import dataclass
from typing import Protocol, runtime_checkable
from urllib.parse import parse_qs, quote, unquote, urlencode, urlparse

from .clock import Clock

#: Media in a review UI is fetched immediately or not at all.
DEFAULT_TTL_S = 900


@runtime_checkable
class UrlSigner(Protocol):
    def sign(self, key: str, *, ttl_seconds: int = DEFAULT_TTL_S) -> str: ...


class SignatureError(ValueError):
    pass


@dataclass
class HmacUrlSigner:
    """`{base}/{key}?expires=<epoch>&sig=<hex>`, signed over key+expiry.

    The expiry is inside the signed message, so a client cannot extend its own URL — the mistake
    that makes a "signed" URL decorative.
    """

    secret: bytes
    base_url: str
    clock: Clock

    def sign(self, key: str, *, ttl_seconds: int = DEFAULT_TTL_S) -> str:
        if ttl_seconds <= 0:
            raise ValueError("ttl_seconds must be positive")
        expires = int(self.clock.now().timestamp()) + ttl_seconds
        signature = self._digest(key, expires)
        query = urlencode({"expires": expires, "sig": signature})
        return f"{self.base_url.rstrip('/')}/{quote(key)}?{query}"

    def verify(self, url: str) -> str:
        """Return the key if the URL is intact and unexpired; raise `SignatureError` otherwise."""
        parsed = urlparse(url)
        params = parse_qs(parsed.query)
        try:
            expires = int(params["expires"][0])
            signature = params["sig"][0]
        except (KeyError, IndexError, ValueError) as exc:
            raise SignatureError("malformed signed URL") from exc
        prefix = urlparse(self.base_url.rstrip("/")).path
        # Percent-decoded before verifying: the signature is over the real key, and the reference
        # corpus is Hebrew-named, so encoded paths are the normal case rather than the exotic one.
        key = unquote(parsed.path[len(prefix) :].lstrip("/"))
        if not hmac.compare_digest(signature, self._digest(key, expires)):
            raise SignatureError("signature mismatch")
        if expires <= int(self.clock.now().timestamp()):
            raise SignatureError("signed URL expired")
        return key

    def _digest(self, key: str, expires: int) -> str:
        message = f"{key}\n{expires}".encode()
        return hmac.new(self.secret, message, hashlib.sha256).hexdigest()


@dataclass
class StorageUrlSigner:
    """Delegates to a `Storage` backend that signs for itself (S3, GCS, and `FakeStorage`)."""

    storage: object  # pfs_contracts.protocols.Storage — duck-typed to avoid a hard import

    def sign(self, key: str, *, ttl_seconds: int = DEFAULT_TTL_S) -> str:
        return str(self.storage.signed_url(key, ttl_seconds))  # type: ignore[attr-defined]


def sign_optional(signer: UrlSigner, key: str, *, ttl_seconds: int = DEFAULT_TTL_S) -> str | None:
    """Sign a key, or return None for an empty one.

    A missing preview is a normal state — a clip that has not generated yet has no video — and it
    must render as an absent field, never as a URL that 404s.
    """
    if not key:
        return None
    return signer.sign(key, ttl_seconds=ttl_seconds)
