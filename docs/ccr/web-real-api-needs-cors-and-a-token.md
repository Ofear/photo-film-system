# CCR · `src/pfs_api/` — a browser cannot reach the real API, and cannot get a token to try

**Filed by:** S10 (Web App)
**Date:** 2026-08-20
**Target:** `src/pfs_api/` (owned by S9 — **not edited by S10**) and `openapi.yaml` (owned by S1)
**Status:** OPEN. Both items have a **dev workaround already in `web/dev/`**, so nothing is
blocked today; neither workaround is a production answer.

The web app now talks to the real API. Everything below was measured while doing it, against
`uvicorn` serving `create_app()` on 127.0.0.1:8099, with the app in Chrome 151 on 127.0.0.1:8789.

---

## 1. There is no CORS middleware, so a browser on any other origin is refused

**What's wrong.** `create_app()` installs `install_handlers` and four routers and nothing else:

```python
# src/pfs_api/app.py
app.state.container = container or Container()
install_handlers(app)
for router in (projects.router, gates.router, jobs.router, credits.router):
    app.include_router(router, prefix=API_PREFIX)
```

No `CORSMiddleware`, so there is no `access-control-allow-origin` on any response and no
`OPTIONS` handler for a preflight. A page served from anything other than the API's own origin
cannot call it: the browser refuses before the request leaves. Measured, both halves:

```
$ curl -i -X OPTIONS http://127.0.0.1:8099/api/v1/projects \
    -H 'Origin: http://127.0.0.1:8789' -H 'Access-Control-Request-Method: GET'
HTTP/1.1 405 Method Not Allowed
allow: POST
{"detail":"Method Not Allowed"}          <- a preflight has nothing to answer it

$ curl -D - -H 'Origin: http://127.0.0.1:8789' -H 'Authorization: Bearer dev-token' \
    http://127.0.0.1:8099/api/v1/credits | grep -i access-control
                                          <- no header, so the browser discards the body
```

This is not a defect in S9. It is a deployment question S9 was never asked: nothing served a page
before this session, so nothing needed an origin policy.

**What S10 did instead of asking for a change.** `web/dev/serve.js` serves the app *and* proxies
`/api/v1/*` to the API, so the page and the API share an origin and the question does not arise —
the same trick `mock/server.js` already used. The proxy forwards `authorization` and the multipart
`content-type` verbatim (a rewritten boundary turns a valid upload into a 422 that looks like an
app bug) and logs every request with the status it got back.

**What is actually needed, and when.** A decision, not code, until the app is deployed anywhere:

* **(a) Same origin in production too** — the app is served by whatever serves the API (a static
  route, a CDN in front of both, or an ingress that maps `/` and `/api/v1` to different
  upstreams). Then no CORS is ever needed, and this CCR closes with no change to `src/pfs_api/`.
  **S10's recommendation**, because an allow-list that is wrong is a support incident and an
  allow-list that is loose is a token-theft surface.
* **(b) Separate origins** — then `src/pfs_api/` needs `CORSMiddleware` with an **explicit**
  origin list from configuration (never `*`, because the app sends a bearer token),
  `allow_methods` covering `GET POST PUT DELETE`, and `allow_headers` covering `authorization`
  and `content-type`.

`web/dev/real_api.py --cors http://127.0.0.1:8789` exists to prove (b) works from the browser,
and is dev-only: it adds the middleware from *outside* the package, so `src/pfs_api/` still has no
CORS story of its own.

---

## 2. There is no way for a client to obtain a bearer token

**What's wrong.** Every router depends on `deps.principal`, which resolves an
`Authorization: Bearer` header through `Container.tokens`, an in-memory `TokenStore`. A fresh
container has **no tokens**, and `openapi.yaml` has no login, signup or token operation. So a
freshly-served API answers every request with

```
HTTP/1.1 401 Unauthorized
{"detail":"missing bearer token"}
```

and there is no request a client can make to fix that. The tests do not hit this because
`conftest.py` calls `container.provision(...)` directly, which is a Python call, not an HTTP one.

**What S10 did instead of asking for a change.** `web/dev/real_api.py` provisions a tenant, an
owner and one token at boot and prints it, so the app has something to send. That is a dev
launcher, not an auth system.

**What is actually needed.** A real answer to "where do tokens come from", which is a product
decision above S9: an identity provider, an API-key screen, or a session cookie. Two things worth
recording now, both cheap and both from the same measurement:

1. **`TokenStore` is per-process and in-memory.** With Postgres now wired
   (`container.postgres_container` → `PostgresTokenStore`), a token can outlive a restart — but the
   *first* token still has to be minted out of band. Whatever mints it wants to be one named place
   rather than a launcher flag.
2. **401 is undeclared in `openapi.yaml`.** `docs/ccr/api-gate-reject-and-402.md` §3 already notes
   this. It matters more now that a real client can hit it: see the sibling CCR on error bodies.

---

## 3. Nothing serves the app

Stated only so it is not rediscovered: `src/pfs_api/` mounts no static files and no `/` route
(`GET /` is a 404). That is correct for an API. `web/dev/serve.js` covers dev; production is
option (a) or (b) of §1.
