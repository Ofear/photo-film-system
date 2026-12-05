# PFS — Session handoff, 2026-08-26 (evening)

**Read this, then `docs/STATE.md`.** This file is the detail for resuming mid-flight; `STATE.md`
is the short standing answer to "where are we". If they disagree, `STATE.md` is stale — fix it
rather than trusting this.

Repo: the repo root. Resume from that directory so `CLAUDE.md` loads.

---

## 1. Ninety-second version

Twelve sections, wired to each other and to a real API, a real browser and a real database.

**Two big things changed today.**

1. **The wall came down.** All three fixes of `a-chained-clip-can-never-be-compiled` have landed.
   A chained clip now compiles, and the compiled prompt now actually reaches the provider.
2. **PFS is no longer only a photo-to-film system.** It can take a **written script plus
   reference images** and generate in reference mode. Proved end to end twice on a real client
   brief, with real video out the other end.

```
2702 tests · 0 failures · 0 errors · 66 skipped      (verified 2026-08-26, this session)
ruff check .  ->  All checks passed!
HEAD  2742e66   docs: handoff and STATE rewritten for the state four days of work left behind
working tree: 22 files modified, 10 new, NOTHING COMMITTED
```

Counted from a JUnit report, not the terminal: `addopts = "-q"` hides the summary line. Use
`--junit-xml`. The fast suite takes ~2½ minutes — longer than a default Bash timeout, so run it
in the background.

Run: `.venv/bin/python -m pytest tests -m "not fixtures"`. Corpus tier is `-m fixtures` (needs
ffmpeg + the 244 MB fixture set; **skips** rather than fails without them).

---

## 2. The wall is down — all three fixes

`docs/ccr/a-chained-clip-can-never-be-compiled.md`. It was the parked next action for four days.

| Fix | What landed |
|---|---|
| **1. The graph edge** | `COMPILE(clip N+1)` now depends on `CHAIN_FRAME(clip N)`. Before, all 23 prompts were written at gate B, and a chained clip's opening must be written from the previous clip's **real** ending. `graph.py` |
| **2. A producer for `prev_clip_ending`** | `prose.resolved_opening_clause(facts)` turns `ResolvedFrameFacts` into the one clause. The facts come from `FrameInspector`; the **words stay in S5** |
| **3. `stage()` is called** | `PayloadStagingModel` in `pfs_pipeline/ports.py` |

**Fix 3 was the money one, and it was worse than the CCR said.** `MiniMaxH3Adapter.submit` reads
`self._staged.get(...) or self.compile(spec, self._default_context())`. Nothing ever called
`stage()`, so every real submission re-compiled from a **default** `ClipContext` — no
`prev_clip_ending`, an invented `position_in_film`. Stage ⑧ had already written the correct
prompt, gated it, and recorded its hash. The model generated from a different one, at $35–40 a
film, and every artifact said otherwise.

**Why nobody noticed for weeks: `FakeVideoModel` had no `stage()` and the real adapter did.**
There was no method to be left uncalled, so no test could see it. *A fake that is easier than
reality is a lie every section inherits.* The fake now has `stage()` and records
`staged_payloads`.

**`stage()` had a second bug, found by a live 400.** It stored the payload verbatim and `submit`
posted that body. But a compiler is handed asset **ids**, not paths, so its body is text only —
six scenes went out with **no reference image attached** and came back HTTP 400. Nothing was
charged and the escalation was correct. `_finalise(spec, payload)` now rebuilds the wire body for
both the staged and the self-compiled path. **The division: a compiler owns the prose, the
adapter owns the wire format.**

### Verified, not assumed

`test_every_clip_in_the_film_compiles_and_nothing_is_deferred` — `deferred_prompts == {}` on a
whole film. It used to hold 5 of 7 clips.

---

## 3. The scripted route — a film from a written script

`docs/ccr/a-film-can-now-be-made-from-a-script.md` (286 lines; read its **Correction** section).

A `SceneBrief` is **words, a length, and references. Nothing else.** No camera enums, no person
actions, no occluder, no device family. Those fields exist on the photo route because a
transition between two photographs has a few mechanisms that work and a long list that fail. A
written scene is not that problem.

```
SceneBrief(scene_id="scene-3", text=<the scene, as written>, duration_s=7,
           reference_asset_ids=("panel-3",), continues_previous=True)
```

| Piece | Where |
|---|---|
| `plan_scripted_film` | `src/pfs_planning/script.py` |
| `H3ScriptCompiler` — third dialect, LLM-backed | `src/pfs_models/compilers/h3_script.py` |
| `MiniMaxLLM` — the repo's **first real `LLMProvider`** | `src/pfs_models/minimax/llm.py` |
| `build_scripted_pipeline` | `pfs_pipeline/compose.py` |
| `drive` — the production driver | `src/pfs_pipeline/driver.py` |

**The same API key answers both the video and the text endpoint** (`MiniMax-M2`). One credential.

**Where the guarantee lives, and it is not the instruction.** The compiler tells the model ten
craft rules because telling it helps. It is not trusted: `prose.self_check` runs on the finished
prompt and **raises**. A model that trips a gate twice compiles to nothing and spends nothing.
Measured: the brief's scene 2 contains dialogue, the model wrote *"asks her how many studies"*,
the gate caught `'ask'`, and the retry returned *"turns to look at it, then takes it in both
hands"*.

**A scripted film skips stages ②–⑦.** They exist to *discover* a film from photographs — a
written script already decided all of it. `FilmPlan.scripted` selects a shorter graph: ingest and
anchor the references, **Gate A and Gate B still run** (`CLAUDE.md` rule 8 gets no exemption),
then every generation stage unchanged. `translate_plan` refuses a plan that mixes the two routes.

**QC needed no change, and that is the finding.** A scripted clip sets
`from_photo == to_photo`, and `metrics.dissolve._is_scene_change` and `metrics.coverage.is_exempt`
both read exactly that comparison. One written scene does not change scene inside itself. A
validator now enforces the two ids agreeing.

---

## 4. Five craft rules that cost real takes today

Both are in `H3ScriptCompiler.RULES`, both are pinned by tests, and both **name the replacement**
rather than only forbidding the mistake. That is the lesson this project keeps re-teaching: on the
Dairyco film, adding *"never cuts"* to a prompt that cut made it **worse**, 11.6× → 14.5×.

**Rule 9 — never ask for stillness.** A reviewer said a character's head movement was
exaggerated. The brief was rewritten to *"she stays almost still"*. The model read "still" as
**idle time**:

| Scene | Before | After rule 9 |
|---|---|---|
| 1 | motion **0.51** | 1.22, tail 0.00s |
| 3 | motion **0.62**, tail **2.62s** | **3.28**, tail **0.00s** |
| 5 | motion **0.73** | **3.30** |

(A healthy scene in the same film measures 4.36–11.41.) To show *less* movement, write **small
continuous** movement — a hand rising slowly, shoulders settling, a slow breath.

**Rule 10 — a thing stopping is not the shot stopping.** The brief's scene 5 is *"the chaos stops
instantly, every window freezes"*. That is about the things **in** the shot. The first fix
considered was waiving `no_freeze` for that scene — which would have been F1 wearing a creative
hat. The right fix: let the named things hold, and say what keeps moving.

**Rule 6, corrected — the three-thing limit counts ACTIONS, not objects.** The owner's verdict on
the second take was *"v1 had a feeling of really a chaos, v2 was not like this"*, and it was right.
Measured, the second take was not short of **motion** — scene 4 went 13.31 → 20.44. It was short
of **density**:

| Scene | mean spatial std (visual density) | mean frame-to-frame motion |
|---|---|---|
| 1 | 77.2 → **56.5** | 14.98 → 3.87 |
| 3 | 65.4 → **54.8** | 5.60 → 8.61 |
| 4 | 52.1 → 50.9 | 13.31 → 20.44 |

The old wording, *"name at most three things happening at once"*, was written against a real
failure — eleven simultaneous activities losing eight of them. But the writer read it as a cap on
**objects** too, so scene 4 came back with three people and **zero** floating panels while the
reviewer had asked for eleven things at once. A wall of windows is ONE thing described once. A
brief whose whole subject is overload has to be allowed its crowd.

**Rule 11 — always name the shot size, chosen from what must be VISIBLE.** This was the single
biggest cause of the calm second take, and nothing in the brief asked for it. Satisfying rule 9
meant writing a hand rising to a forehead, a tightening brow, a slow blink. All face. The model
frames for what it is given, so scene 3 arrived as a **portrait** — and the column of systems, the
stacked binders and the whole room were simply outside the frame. The first take, which said
nothing about her face, stayed wide and held fourteen windows. `SCENE_SCHEMA["camera"]` now asks
for the shot size first, because it decides how much of the brief exists at all.

**Rule 12 — a reference image is a LOOK, never a LAYOUT.** The reviewer's own six-panel storyboard
caused this. Those panels are graphic-design mock-ups: pill-shaped labels in a straight column down
the left edge, a straight row along the bottom, evenly spaced and squared to the frame. Handed to
the model as a reference, **the arrangement is what came back** — two neat columns of glowing
labels, which is a slide, not a crowded office. Overload has to be written as DISORDER: different
sizes, different depths, tilted, overlapping, some half outside the frame.

Third take, with rules 6/11/12 in place and the room text no longer describing a clean desk:

| Scene | density v1 → v2 → **v3** | motion v1 → v2 → **v3** |
|---|---|---|
| 1 | 77.2 → 56.5 → **71.5** | 14.98 → 3.87 → **5.53** |
| 3 | 65.4 → 54.8 → **56.5** | 5.60 → 8.61 → **9.99** |

Scene 1 came back with ~14 layered document windows, scene 3 wide over-the-shoulder with ~20
windows at many sizes and depths. **Read the frames as well as the numbers here**: bright flat
glass panels lower a spatial-std score while filling the frame, so density under-reports a swarm of
interface windows. One thing survived — the left column of pill labels in scene 3 is still a
straight column. Rule 12 only half-won against a reference that strong.

---

## 5. What the live runs proved about QC

The second run stopped like this, and **that is the system working**:

```
blocked: qc/clip-01#2, qc/clip-03#2, qc/clip-05#2 = escalated
  verdict=repair  severity=degrading  shippable=True
  reasons=['frozen_samples', 'low_mean_motion']
```

QC measured three weak takes, spent one retry each, and escalated to a human with the numbers.
Note **`shippable: True`** — the engine is not claiming the takes are unusable, it is refusing to
make that call itself. `handle_qc` says *"never silently ships"* and means it.

**Do not "fix" this into an auto-ship.** It is the designed behaviour.

---

## 6. The environment

* **Postgres exists.** No host binaries, but Docker works. Container `pfs-pg`:
  `postgresql://pfs:pfs@127.0.0.1:55432/pfs`, PostgreSQL 16.15.
* **Database tests skip, they do not fail.** 65 of them, unless `PFS_DATABASE_URL` is set.
* **npm is unreachable.** `registry.npmjs.org` resolves to `::1`. `web/` is zero-dependency by
  necessity.
* **System ffmpeg (4.3) has no working H.264 encoder.** Always resolve via
  `imageio_ffmpeg.get_ffmpeg_exe()`. `pfs_assembly.ffmpeg_exe()` already does.
* **The MiniMax key is not stored between sessions.** Re-supplied by the owner, written to
  `<scratchpad>/.minimax_key`, chmod 600. Never echo it, never commit it. It works for **both**
  the video and the text endpoints. Free auth probe:
  `GET /v2/query/video_generation/000000000000000000` — 401 means a bad key.
* **MiniMax has an undocumented task LIST endpoint**: `GET /v2/query/video_generation?limit=20`
  returns recent tasks with ids, status, duration and ratio. It recovered a run whose task ids
  were lost. Treat it as luck, not design — see §8.

---

## 7. Traps — already paid for. Do not redo these.

* **A `fixture`-tier or database-tier test SKIPS, it never fails — and it did not.**
  `skip_without_corpus` guards on the corpus FOLDER existing, so it fires on a machine with no
  fixtures and does nothing when the folder is there but an individual clip has been renamed or
  removed. `clip_14b` and `clip_14c` left the fixture set (a sibling is still on disk marked
  `_TODELETE`) and their two tests **failed** instead of skipping. `find_clip` now calls
  `pytest.skip` on a missing file. The line stays sharp: a missing FILE is an environment fact
  and skips; a file that decodes and then measures wrong is a code fact and still fails.
* **`read_project` mangled the path of any speed-changed clip, and it cost seven tests.** MLT
  writes a clip whose speed was changed as a `timewarp` producer, and `resource` then holds
  `"<speed>:<path>"` — `1.25:/home/.../a.mp4` — with the real path in `warp_resource`. Read
  verbatim, that string is not absolute, so it was joined onto the project folder to give
  `.../final videos/1.25:/home/.../a.mp4`, which cannot be opened. Two speed-changed clips in
  the reference project took **seven tests down at setup**. Fixed in
  `pfs_assembly.kdenlive.read_project`.
* **A golden constant must come from somewhere INDEPENDENT of the code under test.**
  `REFERENCE_FRAMES = 4215` was hardcoded, the owner re-cut `Dairyco-2026.kdenlive` to replace four
  transitions, and the film became 4063 frames. The reader tracked the change; the constant did
  not. Five tests failed while reporting nothing true — **the reader was right and the number was
  stale.** The ground truth is now read from the project's own `kdenlive:maxduration`, so it
  survives the next re-cut and still catches a reader bug. Editing a stale constant to match
  whatever the code produces would have deleted the test's reason for existing; the music start
  frame (730 → 579) got the same treatment, pinning *the bed does not start at the head* rather
  than a frame number the owner moves every edit.
* **Migrations that have never run are guesses.** Three files applied cleanly and had five
  semantic defects, one a cross-tenant read.
* **An RLS test must connect as a non-superuser.** As the owner, RLS is skipped *silently*.
* **Adding a member to a `runtime_checkable` Protocol is BREAKING** (**AC-C-08**). Adding a whole
  new Protocol is fine.
* **`FilmAssembler.assemble_cuts` is named that on purpose.**
* **`web/mock/server.js` defaults to port 8787, which `workerd` owns here.**
* **`web/src/api/generated/` is generated, not source.**
* **Do not relax V7 to make a route plannable.**
* **From the production runs:**
  * **A failed download must resume, never regenerate.** HTTP `Range` from the bytes on disk.
  * **Anchor padding leaks into the video.** But padding a *reference* image is safe — reference
    mode pins no frame. Different rule for a different role.
  * **The model returns ~4.46s when asked for 4s.** Budget from measurement.
  * **`Capabilities.min_image_px` is 256 and ingest enforces it.** A storyboard panel at 818×240
    was rejected, correctly and before any spend. Normalise reference art first.
  * **`drive` needs BOTH halves of time.** Its first version only slept — on a `ManualClock`
    `now()` never moves, so it slept forever and its own test **hung** rather than failed. It
    jumps an advanceable clock and sleeps only when it cannot.
  * **The sanctioned-negation list is not a style guide, and a near-miss in it costs a scene.**
    A brief with two people handing over a document wrote the no-speech clause as *"NEITHER OF
    THEM SPEAKS and no mouth moves"*. Both halves are refusals to fabricate speech; both were
    **rejected**. `"neither of them speaks"` was absent from `SANCTIONED_NEGATIONS`, so the scan
    saw `speak`; `"no mouth moves"` was absent too (the list had only *"no mouth forms words"*),
    so it saw `mouth`. The compile failed, five of six scenes generated, the sixth did not — and
    a *different* scene with the same wording got through only because the writer model happened
    not to copy it. That is luck. Any writer, human or model, reaches for whichever negation fits
    the sentence, so the list now covers the normal phrasings and a test pins both directions:
    every added wording passes, and a real speech leak sharing the sentence is still caught.
  * **A provider 402 pauses the job and charges nothing.** `insufficient_balance_error (1008)`.
    Two clips came back `status: failed` with `usage: {}` — verified per task id, not assumed.
    `handle_generate` pauses rather than failing the chain, which is right: the film is resumable
    once the balance is topped up. Check `usage` before deciding anything was paid for.

---

## 8. The one I walked into with my eyes open

`build_runtime` has no default `repo` and says why: *"defaulting to them would look like a wired
system and be a single process's memory."*

I used `InMemoryStepRepository` for a live run anyway. The process ended, and it took **all six
external task ids** with it — the only record of what had been paid for. I got them back only
because MiniMax happens to expose a task list.

**For anything that matters, pass a durable repository.** `driver.py`'s docstring now says so.
The client script also mirrors task ids to a JSON file as they are assigned, which is cheap
insurance and not a substitute.

---

## 9. Open CCRs — 13 of 41

`ls docs/ccr/` and grep `Status`. Every verdict lives **on the CCR**, not only in a commit
message.

| CCR | Why it matters |
|---|---|
| `two-credit-ledgers-price-the-same-film-differently` | **the next big one.** `POST /jobs` reserves credits and hands over a `reservation_id` **nothing in the orchestrator reads**. A launcher with a fresh ledger runs a real film against imaginary credits. Read before wiring a launcher |
| `qc-misses-five-faults-a-real-owner-rejected` | metrics 12–16. A green run the owner rejected |
| `reference-mode-and-anchors-cannot-both-exist` | the vendor rule, plus the brand-exact and landing-bound findings |
| `a-film-can-now-be-made-from-a-script` | today's capability. **LANDED**, kept open for its follow-ups |
| `orchestrator-cannot-apply-an-escalation-decision` | a user's answer to an escalation cannot be applied. Now blocking a real film: three clips are sitting escalated |
| `s5-refuses-the-two-devices-the-product-now-allows` | the owner ruled every device stays selectable (`AC-M2-18`) |
| `a-chained-clip-can-never-be-compiled` | **all three fixes landed today.** Close it after a read |
| `stage-work-cannot-see-its-predecessors-output` | bridged in `pfs_pipeline` rather than fixed |

The rest are S9/S10/S4 items (`web-cannot-find-a-projects-job`, `api-error-bodies-...`,
`planning-*`). Read them before assuming they are closed — a blank status is not a verdict.

---

## 10. What is left, in order

0. **BLOCKED ON THE OWNER: the MiniMax balance is empty.** `HTTP 402
   insufficient_balance_error (1008)`. The third take generated scenes 1, 3 and 5 (**$1.20**,
   verified per task id) and then stopped. Scenes 4 and 6 came back `failed` with `usage: {}` —
   **nothing was charged, so nothing needs recovering**. Scene 2 failed on the negation-list bug,
   now fixed, and needs a fresh compile. Finishing scenes 2, 4 and 6 at 768P is about **$1.44**.
   Nothing else on this list needs a paid call, so work down from item 2 while waiting.
1. **The ratio decision, and it is a real trade-off — do not settle it alone.** The `.docx` asks
   for **4:5 for LinkedIn**. H3 has no `4:5` preset (`3:4` at 0.75 is the nearest tall option;
   `adaptive` reads the ratio off the first reference image). But the density that took three
   takes to win back lives in **wide** shots — craft rule 11 — and a tall frame throws most of
   the room away. Show the owner the wide version before spending a 2K pass (~$4.55) on either.
2. **Metrics 12–16** (§9). The QC engine says PASS on work a real owner rejects.
3. **The two-ledger decision.** Money, and it blocks making the engine a default.
4. **`orchestrator-cannot-apply-an-escalation-decision`** — three clips are escalated right now
   with `shippable: True` and no way for a human's answer to be applied.
5. **`reference_video` continuity for a scripted film.** Possible — both are reference-family
   roles — and it is the stronger form of what the identity lock does today. Needs a serial
   segment, a graph edge on the predecessor's accepted output, and `_build_clip_spec` passing
   that path. Do it if the identity lock proves not to hold a character; that is a measurement.
6. **`deleteAsset` has no button.**
7. **Deployment.** Migrations run against a container, never against a deployed database.

---

## 11. The client work, for context

Not part of the repo. Lives in the session scratchpad under `clientco/`, and the deliverables are kept outside the repo.

* **`Dairyco-2026.mp4`** — 8 chained clips replacing four transitions. Delivered and accepted. The
  truck pass was the hard one: three broken trucks from words, then one good one from a
  **reference video + reference image**, because the model fails at objects that have a *correct
  version*, not at objects.
* **`ClientCo-teaser-v2/`** — 6 scenes, 37.38s, from a `.docx` through the real system.
  Revision 2 answers all six of the reviewer's notes. **Every delivered scene has a clean take
  with no frozen tail.** The owner then rejected it for a reason no metric caught: *"v1 had a
  feeling of really a chaos, v2 was not like this."* Revision 3 (`scenes_v3.py`, craft rules
  6/11/12) fixes it and is **unfinished — the provider balance ran out**. See §10 item 0.

  Worth keeping in mind: revision 2 was better than revision 1 on **every number QC measures**,
  and worse as a film. QC has no metric for visual density, and no metric for a shot size that
  throws the brief out of frame. `mean spatial std` served as a stand-in here and it
  under-reports bright flat interface panels, so frames were read as well as numbers. That gap
  belongs with metrics 12–16 in §9.
* **The face reference is AI-generated (ChatGPT), not a real person.** So there is no likeness
  question and `REQUIRE_RIGHTS_ATTESTATION` has nothing to record here. Worth writing down
  because it looks like a photograph.
* **Known limits of the delivered cut:** some on-screen text is garbled
  (*"Safety Imborla"*) — `text_latin_caps_only` exists for this, and **all copy belongs in the
  edit**. 16:9 not 4:5. No ClientCo logo, on purpose.
* Spend today: about **$10.40** across all runs.

---

## 12. How to work in this repo

* **One section, one directory, no cross-writes.** A section files `docs/ccr/<slug>.md` rather
  than editing shared types.
* **Verify, don't assume.** Today added a fifth kind of integration bug to the four already
  recorded: **a fake that was easier than the real implementation**, which hid an uncalled method
  for weeks.
* **A prohibition does not beat a structure that invites the thing prohibited.** Measured twice.
* Scope `ruff` to your own paths. Don't run `--fix` repo-wide while another agent is mid-edit.
* Don't report a suite green before it has finished running.
