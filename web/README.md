# `web/` — the PFS web app (S10)

Upload, **Gate A** (curation review with explained flags), **Gate B** (the storyboard / beat table),
job progress with per-clip previews, the regenerate dialog with its cost, delivery, and billing.

Built against a mock generated from the repo-root `openapi.yaml`, and — since 2026-08-20 — **also
run against the real `src/pfs_api/`, in a real browser, over real HTTP**. It still does not *import*
from `src/pfs_api/`, and it should not: the only thing they share is the contract.

Which server it talks to is a **runtime** choice, not a build-time one (`src/api/config.js`), and the
header prints the answer on every screen. What works against the real API, and where it stops, is
measured below in "Talking to the real API".

---

## Run it

```bash
node web/mock/server.js                 # http://localhost:8787
node web/mock/server.js --port 9000 --scenario escalation
```

That one process serves both the API and the app, so there is no CORS story. Open the URL and the
whole flow is clickable. If the port is taken it says so and suggests another — and warns that
whatever is already answering there is **not** this mock, so its responses should not be read as
ours.

```bash
node --experimental-strip-types --test 'web/tests/*.test.ts'    # 325 tests
node web/tools/generate-client.js                               # regenerate the client
```

### Run it against the real API

Three scripts in `web/dev/`, all zero-dependency. The API needs `uvicorn`, which is a **dev-only
runner and not a section dependency** — `uv pip install --python .venv/bin/python uvicorn` (it is
deliberately absent from `pyproject.toml`; nothing in `src/` imports it).

```bash
# 1. the real API, with a provisioned tenant + bearer token, and a project seeded at Gate A
.venv/bin/python web/dev/real_api.py --port 8099 --demo --subscribe --credits 2000 \
    --media-base-url http://127.0.0.1:8789/dev-media/v1

# 2. the app, same-origin, proxying /api/v1 to it (so there is no CORS story here either)
node web/dev/serve.js --port 8789 --api http://127.0.0.1:8099

# then: http://127.0.0.1:8789
```

The two evidence generators, which is how every claim on this page was checked:

```bash
node web/dev/probe.js --base http://127.0.0.1:8099/api/v1 --token dev-token   # every operation,
node web/dev/probe.js --base http://127.0.0.1:8788/api/v1 --token any        #  both servers, --json
node web/dev/browser-walk.js --url http://127.0.0.1:8789                     # Chrome, clicked through
```

`probe.js` drives all 18 operations through the *generated client* and prints what came back.
`browser-walk.js` drives the *app* in headless Chrome over the DevTools Protocol — Node 22's
built-in `WebSocket`, nothing installed — including a real `<input type=file>` multipart upload, and
prints every request the page made with its status. Both work against either server.

Cross-origin also works, and is the one case that needs the API's cooperation:

```bash
.venv/bin/python web/dev/real_api.py --port 8102 --demo --subscribe --cors http://127.0.0.1:8788
# the app served by the MOCK, talking to the REAL API:
#   http://127.0.0.1:8788/?api=http://127.0.0.1:8102/api/v1&token=dev-token
```

`?api=` and `?token=` are written through to `localStorage`, so a reload keeps the target. The
default is unchanged — the contract's own `/api/v1` on whatever origin served the page — which is
why the mock needs no configuration at all.

Run both from the repo root or from `web/` — the paths above are repo-root relative; from inside
`web/` drop the `web/` prefix. `npm run mock` / `npm test` / `npm run generate` also work as aliases,
but **do not run `npm install`** (see below).

### Scenarios

The mock ships five, each existing to make one path reachable:

| `--scenario` | What it exercises |
|---|---|
| `happy` | the full path through to delivery |
| `no_subscription` | Gate B approval returns 402 `no_subscription` — free access ends exactly here |
| `insufficient_credits` | 402 with the exact shortfall; the offered top-up clears it |
| `escalation` | `clip_14` fails QC to the cap, escalates, and waits for a decision |
| `runs_out_midway` | a concurrent draw on the balance makes the next segment unreservable; the job pauses and resumes on a top-up |

Switch at runtime without a restart:

```bash
curl 'localhost:8787/__mock/reset?scenario=escalation'
curl 'localhost:8787/__mock/state'
curl 'localhost:8787/__mock/tick?n=5'          # advance generation by hand
curl 'localhost:8787/__mock/top-up?credits=500'
curl 'localhost:8787/__mock/subscribe'
```

`/__mock/*` is deliberately outside `/api/v1` — it is not part of the contract and never will be.
The world otherwise advances one step per `getJob` poll, which makes the browser feel live while
keeping the tests free of wall-clock timing.

---

## Talking to the real API

Everything in this section was measured on 2026-08-20 against `uvicorn` serving
`pfs_api.create_app()` on 127.0.0.1:8099 and `mock/server.js` on 127.0.0.1:8788, with the app in
headless Chrome 151. Two servers built independently from the same `openapi.yaml`, meeting for the
first time.

### What works end to end, in a browser, against the real API

One walk, all of it real HTTP, in the order the page made the calls:

```
200 GET  /api/v1/credits            200 GET  /api/v1/credits/ledger?limit=100
200 GET  /api/v1/projects           200 GET  /api/v1/projects/prj_000001/curation
200 POST /api/v1/projects/prj_000001/curation          <- Gate A approved
200 GET  /api/v1/projects/prj_000001/storyboard
200 PUT  /api/v1/projects/prj_000001/storyboard        <- the editor: reordered, re-devised
200 POST /api/v1/projects/prj_000001/storyboard        <- Gate B approved (the paywall crossed)
202 POST /api/v1/jobs                                  <- job_000001, 108-credit ceiling
200 GET  /api/v1/jobs/job_000001
```

The **storyboard edit** — the screen this section shipped most recently — works fully against the
real re-plan port. Picking a device for a join returns the re-planned route with that join
`chosen_by_user: true` and the quote re-priced, and picking the *banned* one returns its objection
rather than a refusal:

```
PUT /storyboard  {"join_choices":[{… "device_id":"confetti_particles","acknowledged":false}]}
200  ast1 -> ast2  confetti_particles  particle   needs_acknowledgement: true
     V1 blocking: "device family 'particle' dissolves rather than occludes, so both scenes stay
     visible through the transition — measured on confetti (clip 12), light bloom (clip 16)"
     repair: "pick an occluding device, or keep this one and acknowledge it"
```

Also verified against the real API: project creation with the rights attestation (and the 422 when
it is false), multipart upload from a real file input (202, two files counted), the Drive-folder
JSON branch on the same operation, `regenerateClip`, `listEscalations`, `listRenders`, the ledger,
and the 402 at Gate B with the exact shortfall — `{"reason":"no_subscription","required_credits":108,
"available_credits":0,"shortfall_credits":108}`, which is the contract's shape, byte for byte the
one the mock sends. The balance moved on the server as a result: 3200 → 3140 on approval.

**The app was rendered by a browser engine for the first time.** Screenshots at 1280px show the
step ribbon, the cost panel, the beat table and the paywall laid out as intended; the `?api=` target
is printed in the header of every screen.

### Where it stops, and why

Not a wiring problem — the API deliberately holds fakes for three ports today, and each one is
visible from the browser:

| Fake port | What the browser sees |
|---|---|
| `RecordingIngestSink` (S2) | A project the app creates itself **cannot leave the upload screen**. `POST /assets` returns `202 {"accepted":2,"kind":"upload"}`, and then nothing produces assets: `asset_count` stays 0, `GET /curation` is a 404 for ever, and the screen sits on "Reading orientation, de-duplicating, and cropping anchors." That is why `real_api.py --demo` exists — it writes one curation and one storyboard into the repositories, exactly as `tests/api/conftest.py::Seeder` does, so the gates have something real to read. |
| `RecordingJobLauncher` (S6) | The job is created, priced and reserved for real, and then `progress.clips_total` is 0 with `clips: []`. The progress screen renders "0 of 0 clips accepted" honestly and has nothing to poll. |
| `LocalReplanner` (S4) | A storyboard edit works, but every join the user *changed* comes back with `beat: ""` and `compiled_prompt: ""` — the fake refuses to carry prose written for a different transition, which is correct and is visible as two blank beat rows in the table. |

### Every difference found between the two servers

Each row was produced by sending the same request to both with `web/dev/probe.js`.

| # | Difference | Mock | Real `src/pfs_api/` |
|---|---|---|---|
| 1 | **Bearer token** | any non-empty token is accepted | must exist in `TokenStore`, which starts **empty**, and the contract has no login operation — so a server has to be provisioned out of band (`real_api.py` does it and prints the token) |
| 2 | **CORS** | none, and none needed (it serves the app) | none. `OPTIONS /api/v1/projects` → `405`, and a `GET` carrying `Origin:` comes back with no `access-control-*` header, so a cross-origin page is refused by the browser |
| 3 | **401 body** | `{"violations":[…]}` | `{"detail":"missing bearer token"}` |
| 4 | **404 body** | `{"violations":[…]}` | `{"detail":"storyboard 'prj_000002' not found"}` |
| 5 | **409 body** (edit after Gate B approval) | not implemented | `{"detail":"Gate B was already approved … Reject Gate B first (which costs nothing) and then edit."}` |
| 6 | **422 for an off-contract field** | n/a | pydantic's `{"detail":[{"loc":["body","overrides"],"msg":"Input should be a valid list"}…]}`, not `violations` |
| 7 | **A join choice for a pair not in the route** | `422 join_choices: these photos are not next to each other in photo_order` | `200`, and the choice is **silently dropped** — no clip carries the device, nothing is `chosen_by_user` |
| 8 | **Curation/storyboard existence** | fabricated from the upload: 34 assets, a 23-clip route in 4 segments | projections only; 404 until another section writes them (see above) |
| 9 | **Bodies on write operations** | `addAssets`, `approveCuration`, `approveStoryboard` return an empty body | all three return one: `{"accepted":2,"kind":"upload"}`, `{"approved":true,"status":"planning","approval_id":"gta_000001","selected_count":6}`, `{"approved":true,"retry_budget_per_clip":2,"expected_credits":87,"ceiling_credits":108}` |
| 10 | **Thumbnail / preview URLs** | `/mock-assets/thumb/asset_001.jpg`, served by the mock | HMAC-signed absolute URLs at `media_base_url`, which defaults to `https://media.pfs.local/v1` — **a host that does not exist**, so a browser shows broken images until it is configured |
| 11 | **`Project.status` after Gate A** | jumps to `awaiting_gate_b` | stays `planning`; only `GET`/`PUT` storyboard moves it to `awaiting_gate_b`. The app recovers because `openStoryboard` re-reads the project, but a client that trusted the status alone would sit on the planning screen |
| 12 | **Ids and figures** | `prj_0002`, 23 clips at 768p, ceiling 246 | `prj_000001`, whatever was seeded (6 clips at 2K, ceiling 108). Cosmetic, but it is the fastest way to tell which server answered |
| 13 | **`/openapi.json`** | absent | served by FastAPI — another quick way to identify what is on a port |

Statuses agree everywhere they were compared: `201` create, `202` `addAssets` and `createJob`,
`200` on both gates, `402` with the same four fields, `422` from the contract's own rules with the
same `violations` shape.

**What changed in `web/` as a result:** `errorBanner` now reads `detail` as well as `violations`
(rows 3–6). Before that a real 401 showed the user *"getCuration failed: HTTP 401"* while the server
had said *"missing bearer token"* — the one sentence that explained it, dropped. Nothing else in the
app needed changing to talk to the real API, which is the strongest thing the generated client has
done for this section.

**What was filed rather than fixed here** (the API is not this section's to edit):

- `docs/ccr/web-real-api-needs-cors-and-a-token.md` — rows 1 and 2, plus "nothing serves the app".
  Both have dev workarounds in `web/dev/`; neither is a production answer.
- `docs/ccr/api-error-bodies-and-a-silently-dropped-join-choice.md` — rows 3–6 (the contract says
  one error shape, the server has two), row 7 (**the one worth changing**: a user's transition
  accepted with a 200 and then gone), and row 10.

### The port trap, again

`web/dev/serve.js` refused to start on 8788 because the mock already had it, and said so rather than
proxying to a stranger. Ten minutes earlier the same port had answered a `curl` with `prj_0002` and
`asset_count: 150` — the mock's fixtures, which would have been read as the real API's data.
**Check what answered you.** Every dev script here prints its upstream, and the app prints its API
target in the header of every screen for the same reason.

---

## The environment, and what it forced

**npm is unusable here and there are zero third-party packages.** `registry.npmjs.org` resolves to
`::1` and refuses connection; the configured registry (`a private company mirror`) does not resolve.
`npm install`, `npx`, and `npm ping` all hang or fail. `package.json` therefore has no dependency
block and must not gain one — an added dependency would break the build for everyone, not just the
person who added it.

Three consequences worth stating plainly, because each one is visible in the code:

**1. No type-checker exists on this machine.** There is no `tsc` and no way to install one. So
**the types in this directory are documentation that has never been verified.** `types.d.ts` is
generated for editors; the `.js` sources carry JSDoc. Neither has been checked by a compiler, and
nothing in this README should be read as implying otherwise. Confidence lives in the 325 tests, not
in the annotations.

**2. No bundler.** `index.html` loads `src/app.js` as a native ES module and every import is a real
relative path to a real `.js` file. That is why application source is `.js` rather than `.ts` — a
`.ts` app would need a build step there is no tool to perform. Test files *are* `.ts`, run through
`node --experimental-strip-types`, which strips annotations at load time and imports the same `.js`
modules the browser gets.

**3. YAML had to be parsed from scratch.** `tools/yaml.js` is a ~400-line parser covering the subset
`openapi.yaml` uses, written because there is no `js-yaml`. It is verified the only way worth
verifying: its output on the real `openapi.yaml` is **byte-identical to `pyyaml`'s**, compared as
sorted JSON. It throws on anchors, aliases, tags, and multi-line flow collections rather than
guessing — a silently-wrong parse would become a silently-wrong client.

---

## Layout

```
web/
├── index.html, styles.css        the app shell — plain ES modules, no build
├── package.json                  scripts only; zero dependencies, by necessity
├── tools/
│   ├── yaml.js                   YAML subset parser (verified against pyyaml)
│   └── generate-client.js        openapi.yaml -> src/api/generated/*
├── src/
│   ├── api/generated/            COMMITTED GENERATED CODE — do not hand-edit
│   │   ├── spec.js               operation table, schemas, enums
│   │   ├── client.js             one method per operationId + typed errors
│   │   └── types.d.ts            type declarations (unverified — see above)
│   ├── api/adapter.js            the paid/free split and the clip-plan join (no workarounds left)
│   ├── api/config.js             which server to talk to, resolved at runtime (?api=, storage, default)
│   ├── domain/                   the tested core: cost, paywall, gates, curation,
│   │                             storyboard, clips — pure, no DOM
│   └── ui/                       thin view layer: dom.js, components.js, screens/
├── dev/                          run it against the real src/pfs_api/ (see above)
│   ├── real_api.py               uvicorn launcher: provisions a tenant + token, --demo seeds a gate
│   ├── serve.js                  serves the app and proxies /api/v1 to it (same origin, no CORS)
│   ├── probe.js                  drives all 18 operations against either server, prints the answers
│   └── browser-walk.js           clicks the app through headless Chrome over the DevTools Protocol
├── mock/
│   ├── fixtures.js               the reference film's shape, in the pipeline's own vocabulary
│   ├── world.js                  a stateful in-memory PFS; every operation, every path
│   └── server.js                 node:http; routes from the generated operation table
└── tests/                        325 tests, `.ts`, run by node:test
```

The split is deliberate: **logic lives in `src/domain/` and is tested directly; `src/ui/` only builds
DOM nodes.** DOM-heavy rendering is hard to test without packages, so the view layer was kept thin
enough that the parts worth asserting are assertable.

### The generated client

`src/api/generated/` is committed as real source, per the brief — the client is a deliverable, not
something produced at page load. Regenerate with `node tools/generate-client.js`; the diff is
reviewable. The mock server routes using the *same* generated operation table the client dispatches
through, so a path cannot drift between them, and an operation added to the contract surfaces as a
501 naming itself rather than as a mystery 404.

---

## Product facts the UI states, not just enforces

These are in the interface as words a user reads, because that was the brief and because each one is
a place where enforcing silently would be worse than useless.

**Generation is a paid action, and the boundary is designed.** The step ribbon on every screen marks
where payment starts — after Gate B — and labels the earlier steps free. A 402 is rendered as an
offer with the exact shortfall and a top-up button, never as an error banner. Free access ends
*exactly* at Gate B approval (AC-M2-06b): upload, curation and the whole storyboard work with no
subscription and a zero balance.

**Billing is attempt-based with full pass-through, and the cap is the user's protection.** Gate B
shows expected spend *and* the hard ceiling, side by side, and the ceiling moves as the user chooses
the attempt cap (1–3). The approve button reads *"Approve and spend up to 246 credits"* rather than
"Approve". The regenerate dialog's confirm button reads *"Spend 8 credits"* — and is **disabled** if
the cost is not known, rather than guessing a figure.

**The two absorb cases are disclosed, not buried.** There are exactly two — the stall race on an
uncancellable `running` task, and a crash inside the submit window — and the billing screen prints
the whole outcomes table of `docs/06 §5.2`, including the rows where a user pays for an attempt that
produced nothing they can use. `src/domain/cost.js` is the only place that knows the rule.

**An escalation can always be cleared for free.** Hitting the attempt cap offers five choices: two
priced device alternatives, and — free — accepting the clip as it is or dropping the beat. Both free
choices ask for a justification, because accepting a clip the QC engine rejected is a recorded
judgement rather than a dismissal, and the measurement is *not* rewritten to a pass: the clip was
accepted despite it. This exists because the alternative was making a user pay to say "this is fine".

**Nothing here refuses the user, and nothing asks them to justify themselves.** The twelve static
checks are advice: every one of V1–V12 is overridable at Gate B, and there is no screen state where the
only option is to give up. We are not the model — the provider enforces its own terms on everything we
forward, so a refusal here could only ever block something it was willing to generate.

What the UI keeps is the part that had the value: the measurement, in front of the user while changing
it is still free. A finding shows its evidence, offers the fix, and carries a single **Understood**
button. No prose is required — an empty `overrides` value *is* the acknowledgement, and the contract
treats it as complete. Three properties are deliberate: nothing is pre-acknowledged, there is **no
"acknowledge all"** (one button clearing a page of findings would make bulk dismissal the easy path,
which is the opposite of the point), and every acknowledgement can be **undone**, so a misclick is not
final. An optional note sits behind a disclosure for teams that want a written record.

**Rejecting a gate still needs a reason**, and that one is load-bearing rather than ceremonial:
re-planning and re-curation act on the text, so an empty rejection has nothing to work with.

**Gate A explains every flag in words the user can act on.** `PolicyFlag.reason` is rendered
**verbatim** — never re-derived from `rule_id`, never paraphrased. Where a flag arrives *without*
reason text the screen says so and warns against overriding it blind, instead of substituting a
plausible sentence; a guess would let the user override believing they had been told why. With the
default policy pack now empty, the ordinary case is **no flags at all** — so the screen has three
distinct empty states ("nothing was left out", "left out for quality only, no content rule flagged
anything", and the flagged case) rather than one blank panel that could be mistaken for a step that
never ran.

**V10/V11's absence from Gate B is stated on the page.** They depend on the resolved first frame,
which does not exist until the previous clip is generated. A user who thought Gate B validated
everything would have been misled about what they approved.

---

## What the tests cover, and what they do not

`node --experimental-strip-types --test 'web/tests/*.test.ts'` → **325 passing, 0 failing**, ~0.6s.
All of them run against the mock or against nothing; the real API is exercised by the scripts in
`web/dev/`, never by the suite, because a test that needs a Python server running would fail for
everyone who has not started one.

| File | Tests | What it covers |
|---|---|---|
| `yaml.test.ts` | 19 | the parser's subset, and the real `openapi.yaml`'s spine, enums and 402 body |
| `cost.test.ts` | 27 | credit arithmetic against the figures in `docs/06 §5`; the two absorb cases; reservations |
| `paywall-and-gates.test.ts` | 25 | the free/paid boundary, `available` vs `settled`, gate transitions, cold-load resume |
| `curation-and-storyboard.test.ts` | 39 | verbatim flag reasons, override rules, the beat table, approval gating |
| `clips-and-adapter.test.ts` | 40 | the attempt cap, escalation pricing and free resolution, progress, the quote basis |
| `screens.test.ts` | 54 | every screen rendered through a DOM shim; the sentences a user must read |
| `e2e.test.ts` | 41 | the generated client against the mock over real HTTP: happy path, both 402s, both gate rejections, escalation resolved free *and* paid, reload recovery, pause-and-resume |
| `storyboard-editor.test.ts` | 64 | the running order, per-join transitions, detached choices, the unknown cost after an edit |
| `api-config.test.ts` | 11 | the runtime API target: `?api=`/storage/injected/default precedence, persistence, and that the default is still the same-origin `/api/v1` the mock serves |
| `error-shapes.test.ts` | 5 | what the banner shows for each error body the two servers really send — bodies copied verbatim from `web/dev/probe.js` output |

**Genuinely exercised end to end** (a socket, the generated client, the mock's state machine):
project creation with the rights attestation · upload by file and by Drive folder · Gate A with
verbatim reasons · Gate A rejection and re-curation · the 23-clip storyboard in 4 segments · Gate B
approval, rejection, overriding V6 and V1 (both formerly refused) and proceeding, 422 on an override with a
blank reason, 422 on a cap outside 1–3 · a preset pack producing flags while the default pack flags nothing ·
402 at Gate B for
both reasons, with a top-up clearing it · 402 at `createJob` · a lower cap bringing an unaffordable
film into reach · the quote's declared basis, and the client's ceiling matching the one the server
enforces on approval · 23 clips generating to completion · escalation at the cap, then **all three**
resolutions: a paid regeneration, a free `accept_as_is`, and a free `drop_clip` that finishes the film
one beat shorter · 409 for resolving a clip that is not escalated · recovering a running job after a
simulated reload from `Project.current_job_id` alone · pause-on-balance and resume-on-top-up ·
cancellation releasing reservations · delivery of all three renditions · the ledger's four segment
reservations and 23 consume rows.

**Honest limits — what is *not* covered:**

- **A real browser has now loaded it — but no automated test uses one.** This line used to say no
  browser existed here; that was wrong, `google-chrome` is installed, and `web/dev/browser-walk.js`
  drives it over the DevTools Protocol. So the app has been clicked from upload to job creation in
  Chrome 151 against both servers, and `styles.css` has been rendered and looked at (the ribbon,
  cost panel, beat table and paywall lay out as intended at 1280px). What is still true: **the test
  suite never opens a browser.** `tests/fake-dom.js` is a ~90-line shim that proves each screen
  builds its tree without throwing and that the required wording is present, firing listeners
  directly; it does no layout, CSS, focus or real event dispatch. A visual regression would not fail
  a test — it would need someone to run the walk and look. Static serving is verified by HTTP
  (`index.html`, `styles.css` and every module return 200 with correct content types).
- **`src/app.js` is the least-tested module.** Its screen wiring and polling loop have no automated
  test — it needs `document` at import time, and testing it would have meant stretching the shim into
  pretending to be a browser. It is now at least *executed*: `browser-walk.js` runs the whole
  controller, including the resume path and the API-target resolution, in Chrome against either
  server. That is a check someone has to run and read, not one that fails a build.
- **The mock reuses `src/domain/cost.js`** so it and the UI cannot disagree about a number shown to a
  user. That makes "client agrees with mock" a plumbing test, not a proof of the arithmetic. The
  arithmetic is tested separately against the figures in `docs/06 §5`.
- **Multipart parsing in the mock counts parts, it does not decode them.** The mock reports how many
  files arrived, never their bytes. Real ingest is S2's.
- **Auth is a token check, not authentication.** The mock requires a bearer token to be present and
  accepts any value; the contract has no login endpoint, so there is nothing to implement against.
  The real API is stricter — the token must have been issued into its `TokenStore` — which is why
  `web/dev/real_api.py` provisions one and why `docs/ccr/web-real-api-needs-cors-and-a-token.md` §2
  asks where tokens are meant to come from.
- **A dropped clip is reported as `rejected`.** `ClipStatus.status` has no `dropped` member, so the
  mock uses the nearest existing state and tracks the distinction alongside it. Real assembly has to
  know the difference between "QC rejected this" and "a human removed this beat"; that is S8's and
  S9's to settle, and not worth a third CCR from here.

---

## Contract change requests — two RESOLVED, two OPEN

Two were filed against `openapi.yaml` and both were accepted in full, with **all three workarounds
deleted rather than left dormant.** Two more were filed on 2026-08-20, when the app first met the
real API; both are about `src/pfs_api/` rather than the contract, and both are recorded at the end of
this section. `src/api/adapter.js` no longer contains a single contract workaround; what remains there is
ordinary presentation.

- **`docs/ccr/web-gate-b-quote-basis-and-clip-cost.md`** — `Storyboard.quote` did not declare the cap,
  retry factor or resolution that produced it, so the ceiling could not be shown against a cap the user
  was still choosing; and `ClipStatus` had no `duration_s`, so the regenerate dialog could not price an
  attempt. Both blocked a *required* behaviour (state the cost before the user commits). Now: `quote`
  carries `retry_budget_per_clip`, `retry_factor`, `resolution` and `per_clip[]`, and `ClipStatus`
  carries `duration_s` and `resolution`. It also flagged that `V12` was overridable in `pfs_contracts`
  but not in `openapi.yaml`, without picking a side — the HTTP description turned out to be the stale
  one, and **the UI had been refusing a legal override.**
- **`docs/ccr/web-cannot-find-a-projects-job.md`** — no `GET /jobs` and no `job_id` on `Project`, so a
  running job was unreachable after a reload, which a film pausing for days will outlive. And an
  escalation could be regenerated but never *accepted as is* or *dropped*, so the only way to clear one
  was to pay for another attempt — a user paying to say "this is fine", against AC-G-04's own
  precedent. Now: `Project.current_job_id`, and a free `resolveEscalation`. Plus two real typos in
  `openapi.yaml`, both fixed.

**The two OPEN ones, from meeting the real API** (detail and evidence in "Talking to the real API"):

- **`docs/ccr/web-real-api-needs-cors-and-a-token.md`** — no CORS middleware, and no way for any
  client to obtain a bearer token (`TokenStore` starts empty and the contract has no login
  operation). Both have dev workarounds in `web/dev/`, so nothing is blocked; neither is a production
  answer, and §1 needs a deployment decision rather than code.
- **`docs/ccr/api-error-bodies-and-a-silently-dropped-join-choice.md`** — 401, 404, 409 and
  framework-level 422s return FastAPI's `{"detail": …}` where the contract types every error as
  `violations` (handled in `errorBanner`, but the two documents disagree); and a join choice for a
  pair that is not in the resulting route returns **200 and is silently dropped**, where the mock
  refuses it. The second is the one this section would change: the whole point of that screen is that
  the user picks the transition, and a 200 that loses the pick is the "plays perfectly and is wrong"
  failure the module header warns about.

S1 also added `Violation.clip_id` — which this section explicitly did *not* request, arguing the
substring join was correct on every message S4 and S7 actually produce. S1's counter-argument was
better: that is a property of today's wording, not a rule. The join is gone.

### What changed here as a result

| Deleted | Replaced by |
|---|---|
| `adapter.js::jobIndex` — a `localStorage` map of project → job | `Project.current_job_id` |
| the browser-only escalation record, and the screen text explaining it | `resolveEscalation`, a real free call |
| the `Violation.message` substring join | `Violation.clip_id` |
| the `ClipStatus` pricing join | `ClipStatus.duration_s` / `.resolution` |
| `OVERRIDABLE_RULES` (a gate) | `STATIC_RULES` (a list) — **every rule V1–V12 is overridable** |

The `basis` label on the Gate B quote **stayed**, at S1's request and on its own merits: the user is
still sometimes reading a figure the browser computed, and saying so is the part that protects them.
What changed is that recomputation is now *faithful* rather than plausible — it uses the server's own
`retry_factor` and `resolution` instead of assuming the measured defaults.

---

## Deliberately left out

- **A design system.** The CSS is one hand-written file and has never been seen in a browser.
- **Routing by URL.** The app resolves a screen from project status rather than from the address bar,
  so a screen cannot be deep-linked or shared. Adding `history.pushState` is small but was not asked
  for, and the resume path — the one the days-long pause actually needs — works without it.
- **Optimistic updates.** Every action round-trips before the UI changes. Slower, but it means the
  screen never shows a spend or a gate decision the server has not confirmed.
- **Accessibility beyond the basics.** Landmarks, labels, `role`/`aria` on the progress bar, the
  dialog and the cap group are in place, and `prefers-reduced-motion` is honoured. It has not been
  tested with a screen reader, so it is not claimed to be accessible.
- **Retries and offline handling.** A failed request surfaces the server's own words in a banner.
- **The operator/job-DAG UI** — that is S12's.
