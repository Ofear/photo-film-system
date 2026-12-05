# CCR · `openapi.yaml` — a project's job is unreachable, and an escalation has no resolution

**Filed by:** S10 (Web App)
**Date:** 2026-08-19
**Target:** `openapi.yaml` (owned by S1 — **not edited by S10**, per `docs/08 §1`)
**Status:** **RESOLVED** — both accepted in full and applied to `openapi.yaml`.
§1 adopted as option (a), `Project.current_job_id` (one additive field, and the cheaper of the
two S10 offered). §2 adopted verbatim as `POST /jobs/{jobId}/clips/{clipId}/escalation`
(`resolveEscalation`), with `clipId` declared inline to match the neighbouring regenerate path
rather than as a new component. The §2 argument is the strongest thing in either CCR: with no
free resolution, the only way to clear an escalation was to pay for another attempt, so a user
had to spend money to say "this is fine" — while AC-G-04 requires exactly that judgement to be
possible, because `clip_14` and `clip_16b` are in the reference film on those grounds.
Recorded as **AC-M2-15** and **AC-M2-16**.

**S10: delete `adapter.js::jobIndex`'s `localStorage` map and the browser-only escalation
record, and regenerate the client — the contract now has 17 operations.**

**S10 follow-up — DONE** (`web/`, 228 tests passing):

- `adapter.js::jobIndex` is **deleted**, not deprecated — a test asserts the export is gone and that
  only three functions remain, none of them a contract workaround. The app now reads
  `Project.current_job_id` and, on a cold load, rebuilds the whole progress screen from it: job,
  storyboard (for the beat lines), escalations and renditions, with no client-side memory. Verified
  end to end by simulating a reload — `listProjects` → `current_job_id` → `getJob` — which is AC-M2-16.
  `current_job_id` is **absent** rather than null when no job is running, so "no job" cannot be
  misread as "a job with an empty id".
- The browser-only escalation record and the paragraph of screen text explaining it are **deleted**.
  Both free choices are now real `resolveEscalation` calls: the job un-pauses on the server's say-so.
  Each opens a dialog asking for a justification — accepting a clip the QC engine rejected is a
  recorded judgement, not a dismissal — and the confirm button reads "Ship it as it is" / "Drop this
  clip from the film", labelled free.
- Mock: `resolveEscalation` implemented. `accept_as_is` accepts the clip **without rewriting its QC
  verdict to `pass`** — it was accepted *despite* the verdict, and erasing the measurement would
  erase why the decision was needed. `drop_clip` marks the beat dropped, and the completion and
  segment-reservation logic now treat a dropped clip as *settled* rather than outstanding, so the film
  finishes one beat shorter and reports 22 accepted rather than 23. Both write a zero-credit ledger
  row carrying the human's words. A clip that is not escalated gets a **409** (the body is fine; the
  clip has nothing to resolve), an invalid decision a 422.
- Verified over real HTTP that resolving is free: settled balance 772 before, 772 after, job
  `paused/awaiting_input` → `complete`, three renditions delivered.
- §3's two typos are fixed in the contract, so the generator's non-object property filter is no longer
  load-bearing. It is kept as a guard rather than removed, since it costs nothing and the next stray
  key would otherwise become a phantom field in the client.

**Also fixed from S1's verification notes:** the mock now catches `EADDRINUSE` and prints
`port N is already in use — try: node mock/server.js --port N+1`, plus a warning that anything
already answering there is *not* this mock and its responses should not be trusted as such. That
second line is the actual failure S1 hit — a foreign server on 8787 being credited with this mock's
behaviour — and a bare port suggestion would not have prevented it.

---

## 1. There is no way to find a project's job after a reload

**What's wrong.** `POST /jobs` returns a `Job` with its id, and `GET /jobs/{jobId}` reads it back.
There is no `GET /jobs`, no `project_id` filter, and `Project` carries no `job_id`:

```yaml
Project:
  properties: [id, name, status, policy_pack_id, asset_count]
```

So the job id exists only in the response to the one request that created it. If the tab is closed,
the app cannot find the running job again — it can see `Project.status == "generating"` and know a job
exists, but not which one, and therefore cannot show progress, per-clip previews, live spend, or the
escalation list.

This is not an edge case for this product. `openapi.yaml`'s own preamble says a job pauses at a gate
*"potentially for days"*, and AC-M2-03 requires both gates to be **"resumable after days of
pause"**. A film that takes days will certainly outlive the browser tab that started it. The gates
themselves resume fine, because they hang off `projectId` — it is only the generating phase that is
unreachable, which is also the phase where the user's money is being spent.

**Minimal change.** Either one, both additive:

```yaml
# (a) on Project — cheapest, one field
Project:
  properties:
    current_job_id:
      type: string
      description: The job generating this project, if one is running. Absent otherwise.

# (b) or a filter on a new collection GET
/jobs:
  get:
    operationId: listJobs
    parameters:
      - { name: project_id, in: query, schema: { type: string } }
```

(a) is enough for the web app. (b) is more useful for an operator view and for a project that has had
several jobs over its life.

**What S10 does meanwhile.** `adapter.js::jobIndex` keeps a `project_id -> job_id` map in
`localStorage`. It works, and it is the wrong place for it: the mapping is server state, it is lost
when the user switches browser or device, and it cannot be shared with a colleague reviewing the same
project. Recorded here rather than dressed up as a design choice.

**Delete when:** `Project` exposes the job id, or `GET /jobs` accepts `project_id`.

---

## 2. An escalation can be regenerated but never accepted or dropped

**What's wrong.** `GET /jobs/{jobId}/escalations` returns clips that "hit the retry cap and need a
decision", each with two priced alternative devices. Choosing one maps cleanly onto
`POST .../regenerate` with `device_family` — that part works, and S10 uses it.

But an escalation has three sensible outcomes and only one is expressible:

| Decision | Endpoint | Cost |
|---|---|---|
| Try a different device | `regenerateClip` with `device_family` | charged |
| **Ship it as it is** — the flaw is acceptable | **none** | should be free |
| **Drop the clip** from the film | **none** | should be free |

"Ship it as it is" is not a hypothetical. AC-G-04 requires that *"the two deliberately-kept flawed
clips are accepted as `degrading`, not rejected"* — `clip_14` (41% frozen) and `clip_16b` (0.67s
black) are in the reference film precisely because a human looked at them and decided they were fine.
The system must let a user make that same call, and right now the only way to clear an escalation is
to pay for another attempt. That is a bad incentive to build into a paid product: the cheapest correct
answer is unavailable, so the user pays to say "actually it's fine".

Note this is also the only decision on either path that the job's own state machine is waiting for —
the job sits at `paused` / `awaiting_input` until the escalation is resolved, and with no resolution
endpoint it can only be un-paused by spending money or cancelling the whole job.

**Minimal change.** One additive path:

```yaml
/jobs/{jobId}/clips/{clipId}/escalation:
  post:
    summary: Resolve an escalation without generating again (free)
    operationId: resolveEscalation
    requestBody:
      required: true
      content:
        application/json:
          schema:
            type: object
            required: [decision]
            properties:
              decision:
                type: string
                enum: [accept_as_is, drop_clip]
                description: |
                  `accept_as_is` keeps the generated clip despite its QC verdict, recorded with the
                  actor as a knowing acceptance (cf. AC-G-04). `drop_clip` removes the beat from the
                  film. Neither generates anything, so neither is charged.
              justification: { type: string, description: Why. Recorded. }
    responses:
      "200": { description: resolved }
      "422": { $ref: "#/components/responses/ValidationError" }
```

**What S10 does meanwhile.** Both choices are offered in the escalation UI, labelled free, and
recorded **in the browser only**. The screen says so in as many words — the user is told the server
still considers the clip open — because silently hiding an escalation the backend is still waiting on
would make the film look finishable when it is not.

**Delete when:** an endpoint exists to resolve an escalation without generating.

---

## 3. Two typos in `openapi.yaml`

Both are cosmetic, neither blocks S10, and both cause a *generated* client to be subtly wrong — which
is why they are worth a line here rather than a shrug. Verified by parsing the document with both
`pyyaml` and S10's own parser; the two agree byte for byte, so this is what the file says, not a
parser artefact.

**(a) A description is truncated by an unquoted comma** — `regenerateClip`, line 269:

```yaml
note: { type: string, description: What to change, in the user's own words }
```

In a flow mapping the comma ends the plain scalar, so this parses as **two** entries:
`description: "What to change"` and a keyless entry `"in the user's own words": null`. The
description loses half its text and the schema gains a junk property. Fix: quote it —
`description: "What to change, in the user's own words"`.

**(b) A `description` sits where a property should be** — `addAssets`, lines 84-88:

```yaml
schema:
  type: object
  properties:
    drive_folder_id: { type: string }
    description: |
      Read-only Drive pull. Note this does not avoid processing…
```

The `description` is indented as a sibling of `drive_folder_id`, making it a *property named
`description`* of the request body rather than documentation of the schema. A generator that trusts
`properties` will emit `description?: string` as a field of the upload request. Fix: dedent it one
level to sit beside `type: object`.

S10's generator filters property values that are not objects, so the junk fields do not reach the
emitted client — but that filter is a workaround for this bug and should not have to exist.

---

## 4. Requested addition to `docs/10-ACCEPTANCE-CRITERIA.md`

| Proposed ID | Criterion | Test |
|---|---|---|
| AC-M2-15 | A project generating a film is fully resumable from a cold load: closing and reopening the app reaches progress, live spend and any open escalation from the project's status alone, with no client-side memory | not yet testable — blocked on §1 above; `web/tests/paywall-and-gates.test.ts` covers the gate half |
