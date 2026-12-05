"""Cross-origin access: off by default, on when configured, never wildcard.

Measured before the change, against `uvicorn` serving `create_app()` on 127.0.0.1:8099 from a page
on 127.0.0.1:8789 (`docs/ccr/web-real-api-needs-cors-and-a-token.md` §1), and reproduced through
`TestClient`, which is the same ASGI app:

    OPTIONS /api/v1/projects   Origin: …:8789, Access-Control-Request-Method: GET
      -> 405 Method Not Allowed
    GET /api/v1/credits        Origin: …:8789
      -> 200 with no access-control-allow-origin, so the browser discards a correct body

Two halves, and the first is as important as the second:

* **The default is unchanged.** `Container()` names no origin, no middleware is installed, and the
  405 and the missing header are still exactly what a caller gets. That is the CCR's own
  recommendation — serve the app from the API's origin and the question never arises — so it is
  pinned rather than quietly replaced.
* **Configured, it works, and only for who is listed.** An origin that is not in the list is
  refused, which is the assertion that distinguishes a policy from a formality.
"""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from pfs_api import create_app
from pfs_api.container import Container
from pfs_api.cors import (
    ALLOWED_HEADERS,
    ALLOWED_METHODS,
    CORS_ORIGINS_ENV,
    origins_from_env,
    parse_origins,
)

from .conftest import Actor

APP_ORIGIN = "http://127.0.0.1:8789"
OTHER_ORIGIN = "http://evil.test"


@pytest.fixture
def open_client(container: Container, acme: Actor) -> TestClient:
    """The same container, plus one allowed origin. `acme` first, so its token exists."""
    container.cors_allow_origins = (APP_ORIGIN,)
    return TestClient(create_app(container))


def preflight(client: TestClient, origin: str, method: str = "GET", headers: str = "authorization"):
    return client.options(
        "/api/v1/projects",
        headers={
            "Origin": origin,
            "Access-Control-Request-Method": method,
            "Access-Control-Request-Headers": headers,
        },
    )


# --------------------------------------------------------------------------- #
# Default: closed, and identical to before
# --------------------------------------------------------------------------- #


def test_by_default_a_preflight_is_still_a_405(client: TestClient) -> None:
    """The measured behaviour, kept. A same-origin deployment needs no CORS and gets none."""
    response = preflight(client, APP_ORIGIN)

    assert response.status_code == 405
    assert "access-control-allow-origin" not in response.headers


def test_by_default_a_response_carries_no_cors_header(
    client: TestClient, acme: Actor
) -> None:
    """No middleware at all, rather than middleware with an empty list.

    An empty allow-list would still answer the preflight — with a 400 and CORS headers — which
    reads like a broken policy instead of an API never meant to be called cross-origin.
    """
    response = client.get("/api/v1/projects", headers={**acme.headers, "Origin": APP_ORIGIN})

    assert response.status_code == 200
    assert "access-control-allow-origin" not in response.headers
    assert "vary" not in response.headers


def test_the_default_container_names_no_origin() -> None:
    assert Container().cors_allow_origins == ()


# --------------------------------------------------------------------------- #
# Configured: the browser can reach it
# --------------------------------------------------------------------------- #


def test_a_configured_origin_gets_a_preflight_it_can_use(open_client: TestClient) -> None:
    """The whole reason this exists: a preflight that answers, naming the method and the header.

    `authorization` is the one that matters — without it every authenticated request fails the
    preflight and the app can read nothing.
    """
    response = preflight(open_client, APP_ORIGIN)

    assert response.status_code == 200
    assert response.headers["access-control-allow-origin"] == APP_ORIGIN
    allowed_methods = response.headers["access-control-allow-methods"]
    for method in ALLOWED_METHODS:
        assert method in allowed_methods
    allowed_headers = response.headers["access-control-allow-headers"].lower()
    for header in ALLOWED_HEADERS:
        assert header in allowed_headers


def test_a_configured_origin_can_read_the_body_it_asked_for(
    open_client: TestClient, acme: Actor
) -> None:
    """The second half of the measurement: a 200 the browser will actually hand to the page."""
    response = open_client.get(
        "/api/v1/projects", headers={**acme.headers, "Origin": APP_ORIGIN}
    )

    assert response.status_code == 200
    assert response.headers["access-control-allow-origin"] == APP_ORIGIN
    # `Vary: Origin` keeps a shared cache from serving one origin's response to another.
    assert "Origin" in response.headers["vary"]


@pytest.mark.parametrize("method", ALLOWED_METHODS)
def test_every_method_the_contract_declares_passes_the_preflight(
    open_client: TestClient, method: str
) -> None:
    """`openapi.yaml` uses GET, POST, PUT and DELETE. A method missing from the list fails the
    preflight, and the failure surfaces in the browser as an unexplained network error."""
    assert preflight(open_client, APP_ORIGIN, method=method).status_code == 200


def test_an_error_response_also_carries_the_cors_header(open_client: TestClient) -> None:
    """A 401 without the header is the worst case: the server explained itself and the browser
    threw the explanation away. The middleware wraps the whole app, error handlers included."""
    response = open_client.get("/api/v1/projects", headers={"Origin": APP_ORIGIN})

    assert response.status_code == 401
    assert response.headers["access-control-allow-origin"] == APP_ORIGIN
    assert response.json()["violations"][0]["message"] == "missing bearer token"


# --------------------------------------------------------------------------- #
# Configured: and closed to everyone else
# --------------------------------------------------------------------------- #


def test_an_unlisted_origin_is_refused(open_client: TestClient) -> None:
    """The assertion that makes the list a policy rather than a formality."""
    response = preflight(open_client, OTHER_ORIGIN)

    assert response.status_code == 400
    assert "access-control-allow-origin" not in response.headers


def test_an_unlisted_origin_gets_no_header_on_a_real_request(
    open_client: TestClient, acme: Actor
) -> None:
    """The request still runs — CORS is enforced by the browser, not the server — but the response
    carries no permission, so the page cannot read it. Asserted so nobody later mistakes the 200
    for a hole."""
    response = open_client.get(
        "/api/v1/projects", headers={**acme.headers, "Origin": OTHER_ORIGIN}
    )

    assert response.status_code == 200
    assert "access-control-allow-origin" not in response.headers


def test_credentials_are_not_allowed(open_client: TestClient, acme: Actor) -> None:
    """`Access-Control-Allow-Credentials` is absent, and that is correct.

    This API authenticates with a bearer header, not a cookie. The flag exists to make a browser
    attach cookies and HTTP auth; promising that for an API with neither would be a claim about
    something it does not use — and it is what makes `*` illegal rather than merely unwise.
    """
    for response in (
        preflight(open_client, APP_ORIGIN),
        open_client.get("/api/v1/projects", headers={**acme.headers, "Origin": APP_ORIGIN}),
    ):
        assert "access-control-allow-credentials" not in response.headers


def test_two_apps_in_one_process_do_not_share_a_policy(container: Container) -> None:
    """The policy lives on the container, like every other setting in this section.

    `create_app` reads it once at construction, so an open app and a closed app can coexist —
    the same reason the container is on `app.state` and not a module global.
    """
    closed = TestClient(create_app(container))
    open_app = TestClient(create_app(Container(cors_allow_origins=(APP_ORIGIN,))))

    assert preflight(closed, APP_ORIGIN).status_code == 405
    assert preflight(open_app, APP_ORIGIN).status_code == 200


# --------------------------------------------------------------------------- #
# The configuration itself
# --------------------------------------------------------------------------- #


def test_a_wildcard_is_refused_with_a_reason() -> None:
    """Not a style rule. A wildcard cannot let a random page read a signed-in user's data on its
    own — no cookies are attached — but it removes containment: a token that leaks anywhere becomes
    usable from a browser against every tenant, with the responses readable."""
    with pytest.raises(ValueError, match="may not be"):
        parse_origins("*")

    with pytest.raises(ValueError, match="may not be"):
        parse_origins(f"{APP_ORIGIN},*")


def test_a_null_origin_is_refused() -> None:
    """`null` comes from a `file://` page or a sandboxed iframe and identifies nobody."""
    with pytest.raises(ValueError, match="null"):
        parse_origins("null")


@pytest.mark.parametrize(
    "entry",
    [
        "http://app.example.com/",  # the commonest paste artifact
        "https://app.example.com/app",
        "app.example.com",
        "ftp://app.example.com",
        "https://",
        "https://APP.example.com",
        "http://user:pw@app.example.com",
    ],
)
def test_an_entry_a_browser_could_never_match_is_refused_at_startup(entry: str) -> None:
    """Each of these starts cleanly and then allows nothing, because Starlette matches the `Origin`
    header by exact string and a browser sends a lower-case scheme-host-port with no path.

    Failing loudly is the lesson from `migrations/0002`, where a policy set that read correctly
    enforced nothing on the two objects that mattered most.
    """
    with pytest.raises(ValueError):
        parse_origins(entry)


def test_the_parser_keeps_order_and_drops_blanks_and_repeats() -> None:
    """Whitespace and trailing commas are what a hand-edited env var looks like."""
    assert parse_origins(
        f" {APP_ORIGIN} , https://app.example.com ,, {APP_ORIGIN} "
    ) == (APP_ORIGIN, "https://app.example.com")


def test_no_env_var_means_no_origins(monkeypatch: pytest.MonkeyPatch) -> None:
    """Default-closed, from the configuration side."""
    monkeypatch.delenv(CORS_ORIGINS_ENV, raising=False)
    assert origins_from_env() == ()
    assert origins_from_env({}) == ()
    assert origins_from_env({CORS_ORIGINS_ENV: ""}) == ()


def test_the_env_var_is_read_only_when_asked(monkeypatch: pytest.MonkeyPatch) -> None:
    """`Container` does **not** default to the environment, on purpose.

    The whole suite builds `Container()` directly, and a field that read the environment would make
    a passing suite depend on the shell it ran in — which `tests/api/conftest.py` promises it does
    not. So setting the variable alone changes nothing; a deployment calls `origins_from_env()` and
    passes the result.
    """
    monkeypatch.setenv(CORS_ORIGINS_ENV, APP_ORIGIN)

    assert origins_from_env() == (APP_ORIGIN,)
    assert Container().cors_allow_origins == ()
    assert preflight(TestClient(create_app(Container())), APP_ORIGIN).status_code == 405
