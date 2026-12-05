# PFS — Current State

**Short by design.** Knowledge lives in `docs/` and `src/`; this file holds only *where we are*,
*what was decided*, and *what happens next*. If something here can be answered by a doc or by
`git log`, it belongs there instead.

---

## 0. Newest finding — a live production run rejected half of a passing set

**2026-08-26.** Eight chained clips were generated against the real MiniMax H3 API to replace four
transitions in `Dairyco-2026.mp4`. This is the first real generation this project has done.

**All eight passed every one of the 11 QC metrics. The owner rejected four of them.** Every fault he
named was reproduced with a measurement afterwards, and none is visible to the metric set:
a sudden re-frame, a stall mid-move, a soft band leaking in from an anchor, a background swapped
mid-shot, and an object that reverses direction across a seam.

The seam where the object reverses measured **2.68** — the second-best join in the run.

→ `docs/ccr/qc-misses-five-faults-a-real-owner-rejected.md` proposes metrics 12–16 and two
conditional guards. Prompt-side lessons are in the playbook under *"Round 2 (2026-08-26)"*.

**Read this before adding a QC metric or trusting a green run.**

A second round on 2026-08-26 replaced one of those transitions and measured three more things
the design does not encode → `docs/ccr/reference-mode-and-anchors-cannot-both-exist.md`:

* **A reference video and `first_frame`/`last_frame` cannot both be sent.** Vendor rule, quoted on
  the CCR. So a reference video costs a clip both anchors: measured 8.39 / 19.62 without them
  against 2.14 / 10.63 with them. Reference mode is available only to a **segment head**.
* **The model does not fail at objects. It fails at objects that have a correct version.** The
  same truck it drew broken three times from words came out right first time from a reference
  video, and an occluder with no correct version at all — a dark jacket crossing the lens — was
  right first time from words alone.
* **`first_frame` is honoured; `last_frame` is a suggestion.** 0.41 and 2.14 forward, against
  10.63, 11.13 and 19.62 when the clip had to land on a successor that already existed.

A third round on 2026-08-26 found the **same class of gap again, from the opposite direction**. A
revision that scored better than its predecessor on **every metric QC has** was rejected by the
owner as a film: *"v1 had a feeling of really a chaos, v2 was not like this."* Motion was up
(scene 4: 13.31 → 20.44) and every frozen tail was gone. What fell was **visual density**
(scene 1: 77.2 → 56.5) and, behind it, **shot size** — a brief written mostly in facial detail came
back framed as a portrait, so the crowd the brief called for was outside the frame entirely.

QC measures neither. `mean spatial std` stood in for density and it **under-reports** bright flat
interface panels, so frames had to be read alongside the numbers. Three craft rules answer the
prompt side (6 corrected, 11 and 12 new — see `HANDOFF §4`); the metric side belongs with 12–16.
**A green run that scores better than the take a human preferred is the finding, not the noise.**

---

## 0a. Newest capability — a film can be made from a WRITTEN SCRIPT

**2026-08-26.** PFS was a photo-to-film system all the way down: `PlanRequest.photos` required,
every clip a transition from photo A to photo B. It can now also take **written scenes plus
reference images** and generate in reference mode.

A `SceneBrief` is **words, a length, and references. Nothing else** — no camera enums, no person
actions, no occluder, no device family. `H3ScriptCompiler` reads the words through an
`LLMProvider` and works the shot out; the three prose gates still decide what may leave, and a
model that trips one twice compiles to nothing and spends nothing.

**Proved end to end on a real brief.** A six-scene LinkedIn teaser: read from `.docx`, planned,
compiled through a live language model, generated against the live MiniMax H3 API, fetched and
assembled. 37.38s of film for $2.80.

→ `docs/ccr/a-film-can-now-be-made-from-a-script.md`. Read its **Correction** section: this CCR
first claimed a scripted film could never have continuity, which was wrong —
`reference_video` and `reference_image` are both reference-family roles and may be sent together.

New in the same pass, each because a real run needed it:

* **`pfs_pipeline.drive`** — the production driver. `SystemClock`'s docstring said one had to
  exist (*"a production driver polls; only a test advances"*) and none had been written, so a
  real film submitted six generations and stopped at "no runnable work".
* **`MiniMaxLLM`** — the repo's first real `LLMProvider`. The same API key answers both the video
  and the text endpoint.
* **`PayloadStagingModel`** — closes fix 3 of the wall. Nothing called `MiniMaxH3Adapter.stage()`,
  so every real submission re-compiled from a default `ClipContext`.
* **`FakeVideoModel.stage()`** — the fake had no `stage()` and the real adapter did, which is
  exactly why nobody noticed. *A fake that is easier than reality is a lie every section
  inherits.*

---

## 0b. The wall is DOWN — all three fixes landed 2026-08-26

**2026-08-26.** `build_job_graph` now makes `COMPILE(clip N+1)` depend on `CHAIN_FRAME(clip N)`
for every clip but a segment head (`src/pfs_orchestrator/graph.py`). That is **fix 1 of 3** in
`docs/ccr/a-chained-clip-can-never-be-compiled.md`, done first and alone as that CCR asks.

Segment heads still compile in the first wave, so segments still fan out. Three new tests pin
both halves and the no-cross-segment-coupling property.

All three fixes of `docs/ccr/a-chained-clip-can-never-be-compiled.md` have landed:

1. **The graph edge** — `COMPILE(clip N+1)` depends on `CHAIN_FRAME(clip N)`.
2. **A producer for `prev_clip_ending`** — `prose.resolved_opening_clause`. Facts from
   `FrameInspector`, words from S5.
3. **`stage()` is called** — `PayloadStagingModel`. This was the money one: nothing called it, so
   every real submission re-compiled from a **default** `ClipContext` at $35-40 a film.

`deferred_prompts == {}` on a whole film now. It used to hold 5 of 7 clips.

**Why fix 3 hid for weeks: `FakeVideoModel` had no `stage()` and the real adapter did.** No
method to leave uncalled means no test can see it. *A fake that is easier than reality is a lie
every section inherits.* The fake has it now.

**Next action is no longer the wall.** See `docs/HANDOFF.md` §10 — the 4:5/2K rebuild the owner
approved, then metrics 12-16, then the two-ledger decision.

---

## 1. Where we are

**Resuming mid-flight? Read `docs/HANDOFF.md` first** — it carries the traps, the in-progress state
of `pfs_pipeline`, and what was already tried. This file is the short standing answer only.

Last updated 2026-08-20, after the policy reversal and the start of Wave 3. Twelve packages built.

| Milestone | Status |
|---|---|
| **M0 — design** | ✅ 12 docs in `docs/` |
| **S1 — contracts** | ✅ reviewed twice, then corrected 24 times against section CCRs |
| **Wave 1 — nine sections** | ✅ all landed, cleaned up, committed |
| **Wave 2 — S8 assembly, S10 web** | ✅ **landed, and both found real defects** |
| **CCR backlog** | 🔄 **11 open of 38.** Four matter; the rest are small. `ls docs/ccr/` and grep `Status` |
| **Policy reversal** | ✅ nothing refuses a creative request; detectors all kept |
| **Wave 3 — integration** | ✅ **wired.** `build_runtime` is real and a whole film runs through the orchestrator with a fake `VideoModel`. The web app talks to the real API in a real browser; the database is real Postgres with tenant isolation proven |
| **A real film finishing** | ❌ **blocked.** A chained clip can never be compiled — §1a item 1 |
| M2 / M3 | not started |

```
2553 passed, 66 skipped (65 need a database), 0 failed  ·  ruff clean
```

Run the fast suite with `-m "not fixtures"`. The corpus tier (`-m fixtures`) needs ffmpeg and
the 244 MB fixture set and *skips* rather than fails without them. The `fixtures` marker is
registered in `pyproject.toml`, so sections no longer declare it in their own `conftest.py`.

The fast suite runs in about 2 minutes. `pyproject.toml` sets `addopts = "-q"`, which hides
pytest's summary line — use `--junit-xml` when you need a count rather than reading dots.

| Section | Fast | Corpus | Package |
|---|---|---|---|
| S1 contracts | 291 | — | `src/pfs_contracts/` |
| S2 ingest | 142 | 14 | `src/pfs_ingest/` |
| S3 analysis | 280 | — | `src/pfs_analysis/` |
| S4 planning | 220 | — | `src/pfs_planning/` |
| S5 models | 188 | — | `src/pfs_models/` |
| S6 orchestrator | 264 | — | `src/pfs_orchestrator/` |
| S7 qc | 244 | 49 | `src/pfs_qc/` |
| S8 assembly | 132 | 20 | `src/pfs_assembly/` |
| S9 api | 278 | — | `src/pfs_api/` |
| S10 web | 245 | — | `web/` — `cd web && npm test` |
| S11 policy | 183 | — | `src/pfs_policy/` |
| S12 telemetry | 342 | — | `src/pfs_telemetry/` |
| **S13 pipeline** | 12 | — | `src/pfs_pipeline/` — see `docs/HANDOFF.md` §4 |

S10 is the one section outside pytest: **zero npm dependencies**, tested with node 22's built-in
runner. `registry.npmjs.org` resolves to `::1` and refuses connection here and the configured
registry does not resolve at all, so there is no `tsc` — `node --experimental-strip-types`
*strips* types, it does not check them. Treat annotations in `web/` as documentation and trust
the tests instead. Do not add a dependency; it would break the build for everyone, not just
the person who added it.

### What Wave 2 established about the product

Both sections were asked to build, and both came back with measurements that changed a document:

* **The film assembles correctly.** Independently reproduced: 4215 frames / 175.63 s /
  2560×1440 / h264+aac, frame-for-frame the hand assembly, **0 stalls**, and only **2 of 24 cuts
  findable by a scene detector** — the transitions really are hidden.
* **`docs/01 §8`'s unconditional one-frame trim was wrong** and is revised to *measure first*.
  The shared anchor frame is never duplicated on this corpus, and trimming anyway costs 7.5 join
  points at `clip_15 → clip_16b`.
* **AC-M1-03b was measured and does not pass** — 1 of 5 known-bad joins reaches < 4.0. Chaining
  stays the default. The defect *model* is vindicated: the estimator independently recovered the
  same horizontal-only ~1.25% widening the human editor applied by hand to exactly those clips.
* **Two product defects in the HTTP contract**, both now fixed: an escalation could only be
  cleared by *paying* for another attempt, and a running job was unreachable after a page reload.

---

## 1a. Next actions, in order

Detail, traps and in-flight state: **`docs/HANDOFF.md`**.

**1. Metrics 12–16, and now a density metric with them.** The wall is down (§0b), so this is the
next action. Two separate live runs have now produced work that passes every metric and that the
owner rejects — first five faults no metric sees (§0), then a whole revision that scored better on
every metric and was worse as a film (§0). The proposals live in
`docs/ccr/qc-misses-five-faults-a-real-owner-rejected.md`; visual density and shot size are the
newest members of the same family. **`shippable: True` on an escalated take is not the bug** —
`handle_qc` never silently ships, and that is designed. The bug is that PASS does not mean good.

*Not blocking, but waiting on the owner:* the ClientCo third take is unfinished because the
MiniMax balance hit `HTTP 402`. Scenes 1, 3 and 5 landed for **$1.20**; scenes 4 and 6 came back
`failed` with `usage: {}`, so nothing was charged and nothing needs recovering. Everything on this
list can proceed without a paid call — `HANDOFF §10` item 0.

**2. The two-ledger decision.** `POST /jobs` reserves the tenant's credits and hands over a
`reservation_id` nothing in the orchestrator reads, so a launcher given a fresh ledger runs a real
film against imaginary credits while the real reservation expires unconsumed. It is why
`engine_container` is not a default and why `build_runtime` refuses to default `ledger`. Money, and
a decision rather than a wiring detail — `docs/ccr/two-credit-ledgers-price-the-same-film-differently.md`.

**3. S5 refuses two devices Gate B offers.** The owner decided every device stays selectable
(`AC-M2-18`), `confetti_particles` and `light_bloom` included. `prose.occluder_sentences` still
raises for both, so a film cannot be generated with a device the product offers. One section moved
after the decision; the other did not.

**4. First real generation run.** Owner's standing rule, 2026-08-20: **not until the system is
built**, then a **2–3 clip smoke test**, never a full film first. Needs the MiniMax key re-supplied;
it is not stored between sessions, must never be echoed, and only `pfs_models` needs it. Unlocks
AC-M1-05 and AC-M2-01/02/04, and would settle whether a whip pan is identity-safe between different
people.

**5. Smaller, and honest about being smaller.** `deleteAsset` has no button — the API can hard-delete
a photo and no screen calls it (removing a photo *from the film* is covered at Gate A by a checkbox,
so only the privacy delete is missing). `stages.NOMINAL_BPM` still bridges the missing plan path for
a film with no music. `soundscape_kind` should become required and free-text `soundscape` dropped.
Deployment: migrations have run against a container, never against a deployed database.

## 1b. How this worked, and why the protocol stays

Nine sections wrote ~48 k lines concurrently in one repo with **zero ownership violations**
(AC-C-05 verified: every changed file was inside its owning package or `docs/ccr/`). Sections
never ran git; the integrator committed each one separately. Wave 2 held to it too: S8 and S10
filed six more CCRs between them and neither touched a shared file.

**25 CCRs were filed and every verdict is recorded in `docs/ccr/*.md`** with the commit that
applied it and which local workaround to delete. The ones that mattered were places the contract
was wrong in ways only a consumer could see:

- **S5** proved fabricated speech is in the *delivered film*: the old enumerated `BANNED_VERBS`
  missed bare infinitives, so *"a woman turns to answer someone behind her"*
  (`prompt-scripts/batch_walk.py:38`) passed the gate, and its clip `clip_11b` is referenced 3× in
  `Dairyco-2026.kdenlive`. `BANNED_VERBS` is now stem-derived.
- **S3** then found the same hole from the other side: V6 scanned only `action`, while `who` and
  `occluder.source_object` are copied verbatim out of vision-model output. Verified before fixing —
  the reported spec produced zero violations.
- **S7** refused to widen a threshold to green its own suite and filed a question instead, which is
  the only reason I found `docs/04 §2` contradicting its own evidence column. Drift now passes at
  **< 2.8**; at 2.5 the reference film scored 67 % on a criterion derived from it.
- **S6** found a *second* absorb case the design never enumerated (crash inside the submit window)
  and generalised the rule correctly: we absorb whenever **our** failure may have caused a
  duplicate charge.
- **S9** drew a distinction the design lacked: exceeding `plan.max_concurrent_jobs` is **422, not
  402** — the account is entitled, the plan is not.

**Mistakes I made, so they are not repeated:** I broke `DownloadStalled` by dropping its
`TimeoutError` base (found by running S5's suite, not by reading my diff — a download hang stopped
becoming a re-fetch, one step from a regeneration the user pays for); I orphaned a comment from its
constant twice while inserting enum members; I ran `ruff --fix` repo-wide while a section was
editing its own files; and I reported a suite green *before* the verification finished, when it was
in fact red. **Scope lint to your own paths, and wait for the run.**

---

## 2. Decisions made (don't relitigate — see the doc for reasoning)

| Decision | Value | Where |
|---|---|---|
| Stack | Python core (`uv`/`ruff`/`pytest`/`pydantic`) + TypeScript frontend | `00 §4` |
| Repo root | the repo root | — |
| Cloud provider | **choose on org fit, not credits** — infra is ~0.2% of unit cost, so a $1k cloud credit is worth ~0.2% of a $1k generation credit | `06 §3` |
| Cloud credits | take Microsoft Founders Hub $1k (or AWS/Google equivalent) for infra; it covers the whole pre-revenue period. Note the 12-month expiry — claim it when building starts | `06 §3` |
| Billing meter | **every attempt**, Kling-style | `06 §5.1` |
| Billing rule | **full pass-through**: if the vendor charged us, the user is charged | `06 §5.2` |
| Absorbed cost (2 cases) | a duplicate caused by **our** failure rather than the user's choice: (1) the stall-race on an uncancellable `running` task, (2) a crash inside the submit window, where we cannot know whether the provider accepted. Both write a zero-credit, vendor-charged ledger row | `06 §5.2` |
| Paywall | upload + curation + storyboard free; the first video second is paid | `06 §5.0` |
| Orchestration | Postgres step state machine + Arq for M1; Temporal only if concurrency demands it | `01 §4` |
| Unattended films | **never** — Gate A stays mandatory | `05 §2` |
| First video model | MiniMax H3 (proven). Credit-funded alternatives are a routing option to validate, not a foundation | `06 §3` |

---

## 3. Open questions

| # | Question | Blocks | Note |
|---|---|---|---|
| ~~1~~ | ~~Corporate vs consumer~~ | resolved | **DECIDED 2026-08-20: both, in parallel.** One product, two tiers; nothing built is wasted. The consumer tier needs a cheap film shape — `docs/09 §3a`, and §1a item 6 |
| 2 | Cloud provider | M1 *deploy*, not M1 code | — |
| 3 | Second video model | M3 | Must support `last_frame` or chaining is impossible |
| 4 | Vendor ToS: may we generate video of real identifiable people commercially? | public launch | User's call: *"I don't care for now."* Recorded as deliberately deferred, not overlooked |

## 4. Parked (designed pessimistically, so confirmation can only help)

- Does MiniMax's "failures are not deducted" rule apply to **pay-as-you-go**? Documented for the
  points path only. One email to support. `09 §3c`
- What happens to an abandoned **`running`** task — charged or not? Same email.
- Per-task cost from the provider's own accounting, for invoice reconciliation.

## 5. Known gaps — deliberately not designed

Cut-to-beat music sync (**unvalidated** — the reference film's song was added by hand, so there
is no fixture) · bumper/end-card templating · vertical/square output · collaborative review ·
user-facing cost forecasting. Full list in `09 §4`.

---

## 6. Where the durable knowledge lives

**Read this before assuming anything was lost.** Nothing important is only in a chat transcript.

| Asset | Path | Note |
|---|---|---|
| Repo `CLAUDE.md` | `./CLAUDE.md` | **auto-loaded** by Claude Code in this repo — the highest-leverage place for rules |
| Design set | `docs/` | 12 docs |
| Acceptance criteria | `docs/10-ACCEPTANCE-CRITERIA.md` | single source, stable IDs |
| Contracts + tests | `src/pfs_contracts/`, `tests/` | committed |
| Contract change requests | `docs/ccr/` | **17 filed, every verdict recorded** with its commit and which workaround to delete |
| Prompt playbook (good + bad, verbatim) | the reference project's prompt playbook (private, not in this repo) | 1293 lines |
| Film record | private (not in this repo) | the finished film |
| Fixture corpus + verdicts | private fixture corpus (not in this repo) | 244 MB, incl. 5 rejected clips |
| Every prompt sent | private prompt scripts (not in this repo) | 37 scripts |

⚠️ **Memory scoping gotcha.** The auto-memory from the film work is keyed to the *old* working
directory (a local agent-memory folder). It will **not**
load in sessions started from this repo. That is exactly why the durable rules were copied into
`./CLAUDE.md` rather than left in memory.

## 7. How to resume in a new session

1. Work from this repo — `CLAUDE.md` loads automatically.
2. Read this file for state, then `docs/08 §3` for the section brief you're picking up.
3. `uv pip install -e ".[dev,sections]"`, then `.venv/bin/python -m pytest -m "not fixtures"` —
   expect 2195 passing, 1 skipped, 49 deselected, ~80 s (ingest's 61 s dominates until its split
   is finished). The full run including the corpus tier is ~2.5 min.
4. The full raw transcript of the design sessions is in
   a local agent transcript folder — append-only
   and survives compaction, but it's hundreds of MB, so grep it rather than reading it.
