"""Cross-origin policy: configurable, default-closed, and no wildcard.

**Why this exists.** `create_app()` installed handlers and four routers and nothing else, so a page
served from any other origin could not call the API at all. Measured against `uvicorn` on
127.0.0.1:8099 from a page on 127.0.0.1:8789
(`docs/ccr/web-real-api-needs-cors-and-a-token.md` §1):

    OPTIONS /api/v1/projects   Origin: …:8789, Access-Control-Request-Method: GET
      -> 405 Method Not Allowed        a preflight with nothing to answer it
    GET /api/v1/credits        Origin: …:8789
      -> 200, and no access-control-allow-origin, so the browser discards a correct body

**The default is still no CORS at all, and that is deliberate.** The CCR's own recommendation is
option (a) — serve the app and the API from one origin, so the question never arises — and this
module does not overrule it. With no origins configured, `install_cors` adds no middleware and
every response is byte-for-byte what it was before. Option (b) is then one setting away instead of
a code change, which is the part that was missing.

**No wildcard, and the honest reason.** `allow_credentials` is off (below), so `*` would not by
itself let a random page read a signed-in user's data: the browser attaches no ambient credential
and the page still needs a bearer token. What a wildcard removes is containment. A token that
leaks anywhere — an XSS on an unrelated site, a paste into a console, a compromised dependency in
someone else's app — becomes immediately usable from a browser against every tenant's data, with
the responses readable. An explicit list keeps the blast radius to origins we chose. It is also a
trap for later: `*` with `allow_credentials=True` is refused by every browser, so a wildcard here
quietly forbids ever adding cookie auth.

**`allow_credentials` is off on purpose.** This API authenticates with an `Authorization: Bearer`
header, not a cookie. `allow_credentials=True` exists to make the browser attach cookies and HTTP
auth, which there are none of here; switching it on would add a header that promises something the
API does not use, and is what makes the wildcard ban a browser rule rather than our choice. Keeping
it off means the bearer header still works — that is governed by `allow_headers`, not by this flag.

**Entries are validated, not trusted.** A browser's `Origin` is a scheme-host-port triple with no
trailing slash, and Starlette matches it by exact string. So `http://app.example.com/` — one
character, the commonest paste artifact — matches nothing, allows nothing, and looks configured.
This section has been bitten twice by policy that reads correctly and enforces nothing (the balance
views in `migrations/0002`), so a malformed entry raises at startup instead.
"""

from __future__ import annotations

import os
from collections.abc import Mapping
from urllib.parse import urlsplit

from fastapi import FastAPI
from starlette.middleware.cors import CORSMiddleware

#: Comma-separated exact origins, e.g. `http://127.0.0.1:8789,https://app.example.com`. Unset or
#: empty means no cross-origin access, which is the default posture.
CORS_ORIGINS_ENV = "PFS_CORS_ALLOW_ORIGINS"

#: The methods `openapi.yaml` actually declares. `OPTIONS` is absent on purpose: `CORSMiddleware`
#: answers the preflight itself and never checks `OPTIONS` against this list — it checks the method
#: named in `Access-Control-Request-Method`.
ALLOWED_METHODS: tuple[str, ...] = ("GET", "POST", "PUT", "DELETE")

#: `authorization` is the one that matters — without it every authenticated request fails the
#: preflight. `content-type` is already in Starlette's safelist and is listed anyway, because a
#: reader of this tuple should not have to know that to believe a JSON POST works.
ALLOWED_HEADERS: tuple[str, ...] = ("authorization", "content-type")


def parse_origins(value: str) -> tuple[str, ...]:
    """Parse the env var's value into exact origins, refusing anything that cannot match.

    Raises `ValueError` naming the offending entry and the fix. Every rejection below is a config
    that would otherwise start cleanly and then refuse every browser, or allow every browser.
    """
    origins: list[str] = []
    for raw in value.split(","):
        entry = raw.strip()
        if not entry:
            continue
        if entry == "*":
            raise ValueError(
                f"${CORS_ORIGINS_ENV} may not be '*'. This API carries bearer tokens and "
                "per-tenant data; list the exact origins that need access, or leave it unset to "
                "serve the app from the API's own origin."
            )
        if entry.lower() == "null":
            raise ValueError(
                f"${CORS_ORIGINS_ENV} may not contain 'null'. A null origin comes from a "
                "file:// page or a sandboxed iframe and identifies nobody."
            )
        parts = urlsplit(entry)
        if parts.scheme not in ("http", "https"):
            raise ValueError(
                f"{entry!r} is not an origin: expected an http:// or https:// scheme. "
                f"An origin is scheme-host-port, e.g. https://app.example.com"
            )
        if not parts.hostname:
            raise ValueError(f"{entry!r} is not an origin: it names no host")
        if parts.path or parts.query or parts.fragment or parts.username or parts.password:
            raise ValueError(
                f"{entry!r} is not an origin: drop the "
                f"{'trailing slash' if parts.path == '/' else 'path, query and credentials'}. "
                "A browser sends scheme-host-port only, and Starlette matches it exactly, so this "
                "entry would allow nothing while appearing to allow something."
            )
        if entry != entry.lower():
            # Compared on the whole entry, not on `parts.hostname`: `urlsplit` lower-cases the
            # host for you, so `hostname != hostname.lower()` is never true and a check written
            # that way silently passes `https://APP.example.com` — which then matches no browser.
            raise ValueError(
                f"{entry!r} is not an origin as a browser sends it: scheme and host are "
                f"lower-case, and the match is exact. Use {entry.lower()!r}."
            )
        origins.append(entry)
    # De-duplicated but order-preserving, so the header a client sees is the config as written.
    return tuple(dict.fromkeys(origins))


def origins_from_env(env: Mapping[str, str] | None = None) -> tuple[str, ...]:
    """Read `PFS_CORS_ALLOW_ORIGINS`. Empty when unset.

    Deliberately **not** the default of `Container.cors_allow_origins`: the whole test suite builds
    `Container()` directly, and a field that reads the environment would make a passing suite depend
    on the shell it ran in — the one thing `tests/api/conftest.py` promises it does not. Whoever
    builds the container for a deployment calls this and passes the result.
    """
    return parse_origins((env if env is not None else os.environ).get(CORS_ORIGINS_ENV, ""))


def install_cors(app: FastAPI, origins: tuple[str, ...] | None) -> bool:
    """Add `CORSMiddleware` iff there is at least one origin. Returns whether it was added.

    No origins means no middleware — not middleware configured with an empty list. The difference
    is visible: an empty allow-list still answers a preflight, with a 400 and CORS headers, which
    reads like a misconfigured policy rather than like an API that was never meant to be reached
    cross-origin.
    """
    if not origins:
        return False
    app.add_middleware(
        CORSMiddleware,
        allow_origins=list(origins),
        allow_methods=list(ALLOWED_METHODS),
        allow_headers=list(ALLOWED_HEADERS),
        allow_credentials=False,  # bearer header, no cookies — see the module docstring
    )
    return True
