# CCR · `src/pfs_api/` — two error bodies the contract does not describe, and one edit that vanishes

**Filed by:** S10 (Web App)
**Date:** 2026-08-20
**Target:** `src/pfs_api/` (owned by S9 — **not edited by S10**), `openapi.yaml` (owned by S1)
**Status:** OPEN. §1 is **handled on the web side already** and needs a contract decision, not a
fix. §2 is the one S10 would actually change, and it is S9's call. §3 is a note for deployment.

Found by pointing the web app at the real API for the first time and comparing every response
against `web/mock/server.js`, which was generated from the same `openapi.yaml`. Evidence is from
`web/dev/probe.js` — the same generated client the browser uses — against uvicorn on
127.0.0.1:8099 and the mock on 127.0.0.1:8788.

---

## 1. `{"detail": ...}` where the contract promises `{"violations": [...]}`

**What's wrong.** `openapi.yaml` types every error response as `violations`, and `schemas.py` is
careful about it — `JoinChoiceBody` and `ResolveEscalationRequest` both carry comments explaining
that pydantic is *deliberately* not allowed to raise, so the 422 carries the documented body.
Four paths still return FastAPI's own shape:

| Case | Real API body | Mock body |
|---|---|---|
| No `Authorization` header | `401 {"detail":"missing bearer token"}` | `401 {"violations":[…]}` |
| A missing project/curation/storyboard | `404 {"detail":"storyboard 'prj_000002' not found"}` | `404 {"violations":[…]}` |
| Editing after Gate B approval | `409 {"detail":"Gate B was already approved … Reject Gate B first (which costs nothing) and then edit."}` | not implemented |
| A request body pydantic rejects | `422 {"detail":[{"loc":["body","overrides"],"msg":"Input should be a valid list"},…]}` | `422 {"violations":[…]}` |

The 401/404/409 sentences are *good* — better than the mock's, in the 409's case. The problem is
only that a client written to the contract cannot read them: it looks for `violations`, finds
nothing, and falls back to whatever it can synthesise.

**What S10 did.** `web/src/ui/components.js::errorBanner` now reads `detail` as well — a string
straight through, a pydantic list as `body.field: message` per line. Before that, a real 401 showed
the user *"getCuration failed: HTTP 401"* while the server had said *"missing bearer token"*: the
one sentence that explained it, dropped. Pinned by `web/tests/error-shapes.test.ts`, whose bodies
are copied verbatim from the responses above.

**What is needed, and it is a choice between two cheap options.** S10 has no preference strong
enough to argue, but the two documents must agree:

* **(a) `openapi.yaml` documents `detail`** for 401, 404, 409 and framework-level 422s, as a second
  error shape. Honest about what the server does; costs every client a second code path.
* **(b) `src/pfs_api/` wraps them** — an exception handler mapping `HTTPException` and
  `RequestValidationError` to `violations` with a `rule_id` (`unauthorized`, `not_found`,
  `conflict`, `contract`). One place, and then the contract's one shape is true everywhere.

Do **not** resolve it by making the pydantic 422 the documented shape only for the two operations
that already work around it: the workaround comments in `schemas.py` say plainly that the general
case is what they are dodging.

---

## 2. A join choice for a pair that is not in the route is accepted and then dropped

**What's wrong.** `PUT /projects/{projectId}/storyboard` validates the *device id* against the
catalogue and refuses an unknown one (good, and loud):

```
422 {"rule_id":"gate_b.storyboard_edit",
     "message":"unknown device_id 'nope' for join ('nope','nope'); selectable devices are
                ['cloth_billow','confetti_particles','walk_through','whip_pan']"}
```

But a choice naming a **known device** for a **pair that is not a join in the resulting route**
returns 200, and the choice is silently gone. Measured against the demo project, whose route is
`ast1→ast0, ast0→ast2, ast2→ast3, ast3→ast4, ast4→ast5, ast5→ast6`:

```
PUT …/storyboard  {"join_choices":[{"from_photo":"…-ast5","to_photo":"…-ast0",
                                    "device_id":"confetti_particles"}]}
HTTP 200
  ast1 -> ast0  walk_through   chosen_by_user=False
  ast0 -> ast2  cloth_billow   chosen_by_user=False
  … no clip carries confetti_particles, and nothing was chosen_by_user
```

The mock refuses the same request: `422 join_choices: these photos are not next to each other in
photo_order: asset_009->asset_001`.

`LocalReplanner` is where it happens — `choices.get(join)` simply misses, and the loop moves on.
The route in `edit_storyboard` cannot see it, because the port returned a storyboard without
complaint.

**Why it matters more than it looks.** The same file already argues the point in the opposite
direction: join choices are keyed by the photo pair *precisely* because an ordinal-keyed choice
"silently reattaches to the wrong join — a film that plays and is wrong" (`schemas.py`,
`JoinChoiceBody`), and `LocalReplanner`'s own docstring says an omitted photo is refused rather than
repaired because "an omitted photo would otherwise vanish from the user's film with nobody saying
so". A dropped *transition* is the same failure one step smaller: the user chose the thing this
whole screen exists for (`AC-M2-17`), the server said 200, and the film does not have it.

It does not bite the app today because the editor only offers joins that exist in the order being
submitted (`web/src/domain/storyboard-edit.js`). It will bite the first client that reorders and
re-chooses in one request, which is exactly what the screen lets a user do.

**What is needed.** `Replanner` should refuse an unmatched join the way it refuses an unknown
device: raise `ValueError`, which `edit_storyboard` already turns into the documented 422. One
sentence per unmatched pair, naming the joins that do exist. **S10's recommendation**, and S10 will
match whatever verdict lands — including "the real S4 planner decides this", in which case the rule
belongs in the CCR that hands the port over
(`docs/ccr/api-storyboard-editing-needs-a-replan-port.md`).

---

## 3. Signed media URLs point at a host that does not exist

`Container.media_base_url` defaults to `https://media.pfs.local/v1`, so every `thumbnail_url`,
`preview_url` and rendition URL the API signs is unresolvable. In a browser that is a page of
broken images at Gate A and on the progress grid — the mock served its own placeholders, so this
had never been seen.

Not a defect: there is no media host yet, and the field is configurable, which is the right shape.
Recorded because it is invisible in tests and obvious in a browser, and because **deployment needs
a real value here before Gate A is usable**. `web/dev/real_api.py --media-base-url
http://127.0.0.1:8789/dev-media/v1` points it at the dev server's generated placeholders so the
layout can be reviewed; the signature is still computed and still ignored by the placeholder route.
