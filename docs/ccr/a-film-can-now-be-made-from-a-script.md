# CCR — a film can now be made from a written script, and the pattern is gone from that route

**Filed by:** the integrator, 2026-08-26, against a real brief — a six-scene LinkedIn teaser
with stock images used only as mood references and no photograph of the thing being filmed
**Against:** `src/pfs_contracts/domain/spec.py`, `src/pfs_contracts/domain/capabilities.py`,
`src/pfs_planning/`, `src/pfs_models/compilers/`, `src/pfs_orchestrator/handlers.py`,
`src/pfs_pipeline/stages.py`, `docs/01`, `docs/02`, `docs/10-ACCEPTANCE-CRITERIA.md`
**Status:** **LANDED**, additively. Every existing spec means exactly what it did.
**Kind:** new capability, plus one boundary decision worth arguing about before it is copied

---

## What could not be done, and why it was not a small gap

The system was a **photo-to-film** system all the way down. `PlanRequest.photos` was required.
Every clip was a transition *from photo A to photo B*. The device library, the occluder
taxonomy, `DeviceFamily`, V7's variety rule and half the QC metric set all exist because a
transition between two photographs has a small number of mechanisms that work and a long list
that fail.

A written brief is a different problem, and the brief that made it obvious was six scenes of
prose with seven Pexels images marked *"illustrative visual reference only"*. There was no
photograph of the subject anywhere, so there was nothing to plan a route through.

---

## What landed

### 1. Contracts, additive

| Change | Why |
|---|---|
| `TransitionSpec.reference_asset_ids: tuple[str, ...] = ()` | look references, by asset id |
| `TransitionSpec.scene_text: str = ""` | the written scene, **verbatim from its author** |
| `TransitionSpec.is_scripted` | either field non-empty. One place holds the meaning |
| `TransitionSpec._a_scripted_clip_is_one_scene` | `from_photo == to_photo` for a scripted clip |
| `Capabilities.validate_request(..., reference_images=0)` | keyword-only, defaulted |

The validator is load-bearing rather than tidy. `metrics.dissolve._is_scene_change` and
`metrics.coverage.is_exempt` both read exactly `spec.from_photo != spec.to_photo` to decide
whether a clip changes scene. One written scene does not change scene inside itself, so both
must exempt it — and they already do, for free, as long as the two ids agree. Letting them
differ would arm the dissolve check against a clip with no occluder to find, which is a
blocking finding on correct work.

The capability check is there because the ceiling is real and the failure is expensive: H3
takes at most nine reference images, and one over the line is a vendor 400 on a path where the
caller is about to be billed. It is checked twice — at planning time, and again in
`_build_clip_spec`, because a repair or a re-plan can change a spec after the plan was made.

### 2. `pfs_planning.plan_scripted_film`

A `SceneBrief` is **words, a length, and references**. Nothing else:

```python
SceneBrief(scene_id="scene-2", text=<the scene, as written>, duration_s=4,
           reference_asset_ids=("ref-2",), role=ClipRole.BODY, constraints=ConstraintSet())
```

No camera enums. No person actions. No phases. No occluder. No device family. That is the
point: asking an author to re-express their scene as `OccluderKind.CLOTH` plus four
`CameraMove`s is asking them to translate it into a vocabulary built for a job they are not
doing, and it loses whatever they meant that the vocabulary has no word for.

It returns the **same `FilmPlan`** the photo route returns, so nothing downstream needs a
second code path. The graph builder, the scheduler, QC and assembly all see one film whose
segments happen to be one clip long.

### 3. Every scripted clip is a segment head, and that is a vendor rule

Reference roles and `first_frame`/`last_frame` are mutually exclusive on H3. So a reference
clip has no anchor on either side, and a clip that cannot be anchored cannot be chained.
Measured on one shot, both ways:

| | join in | join out |
|---|---|---|
| keyframe mode, both anchors real | **2.14** | 10.63 |
| reference mode, no anchors | **8.39** | **19.62** |

One scene, one segment. Verified structurally: a six-scene teaser builds **68 steps, 6
generations, 0 chain edges and 0 CHAIN_FRAME steps**. Every scene generates at once.

`docs/ccr/reference-mode-and-anchors-cannot-both-exist.md`.

### 4. `H3ScriptCompiler` — the compiler with no pattern to fill in

It sends the scene, the film's shape and the standing craft rules to an `LLMProvider` under a
JSON schema, and assembles what comes back into a prompt. No new port was needed: it satisfies
the existing `PromptCompiler` protocol, and `LLMProvider` already existed.

**Where the guarantee lives, and it is not the instruction.** The model is told the rules
because telling it makes a good result far more likely. It is not trusted. `prose.self_check`
runs on the finished prompt and RAISES, exactly as it does for the two hand-written compilers.
A language model is precisely as capable of writing F1 as a human is, and F1 cost the reference
project 2.7 frozen seconds on a 6.6-second clip.

`_write` retries **once**, with the violation quoted back to the model. Measured on the real
brief: scene 2 contains dialogue, the model wrote *"the manager approaches and asks her how
many studies she is managing"*, the gate caught `'ask'`, and the retry returned *"she turns to
look at it, then takes it in both hands"* — the meaning kept, the speech gone. The retry is a
convenience. The gate is the guarantee: two failing answers compile to nothing and spend
nothing.

The eight rules sent to the model are each a paid-for failure, and rule 1 does not merely
forbid speech — it says what to do instead. That matters, and it is measured: on this film,
adding *"never cuts"* to a prompt that cut made it **worse**, 11.6× became 14.5×. A
prohibition does not beat a structure that invites the thing being prohibited.

### 5. The orchestrator honours the mode instead of assuming it

* `_resolve_frames` returns `(None, None)` for a scripted clip. Nothing is missing; there is no
  frame to resolve.
* `_build_clip_spec` reads the mode off the spec. Scripted → `GenMode.REFERENCE` with
  `reference_images` and no anchors.
* `_content_id(None)` returns a fixed `"no-anchor"` marker rather than dropping the term, so
  the cache key keeps its arity and a scripted clip can never collide with a keyframe one.
* `run_deferred_validation` **skips V10/V11 and says so on the step**. A scripted clip has no
  resolved first frame to validate against. Skipped and stated, never silently passed: V11
  exists to catch an opening described from the wrong image, and *"there was no image"* is a
  different fact from *"the image agreed"*.
* `prompt_compiler_version` now names **every** compiler that could have written a prompt in
  the film. Keying on one would let a scripted clip cache-hit across a change to the compiler
  that actually wrote it.

---

## The boundary decision, stated so it can be argued with

`docs/08 §7 item 2` says the planner emits structure and never prose. A scripted clip carries
`scene_text`, which is a paragraph of English sitting on a `TransitionSpec`.

**The claim: this does not breach the boundary.** The rule exists so that no sentence a *model*
reads is composed outside `pfs_models`. `scene_text` is not composed anywhere — it is a
verbatim copy of its author's words, the same category as `soundscape`, which the module
docstring already permits as *"a verbatim copy of analysis output"*. Nothing in `pfs_planning`
reads it, edits it, or decides anything from it. The prompt is still written in exactly one
place.

**What would breach it**, and must be refused if proposed: `pfs_planning` or `pfs_pipeline`
summarising, trimming or rewriting `scene_text`; or `H3ScriptCompiler` being handed a
pre-written prompt to pass through. The second is the dangerous one, because it would look like
a feature.

---

## What is deliberately NOT in this

Each is a separate job, and pretending otherwise would make the boundary meaningless.

| Not included | Why |
|---|---|
| Reading a `.docx` | a document reader produces `SceneBrief`s; it is not planning |
| Drawing the reference images | they are assets, ingested the normal way |
| On-screen text | the corpus is unambiguous. `text_latin_caps_only` and `text_needs_max_res` exist because the model garbles it. A teaser built on eleven lines of copy must not gamble them on a generator — text goes in the edit |
| Speech | still refused, and that is correct. A brief's dialogue becomes an eyeline, which is what rule 1 tells the model to do |
| Chaining a scripted film **on anchors** | impossible while the two modes stay exclusive. A vendor constraint, not a backlog item |

---

## Who is affected

| Section | Effect |
|---|---|
| **S1 contracts** | two new optional fields, one validator, one keyword-only parameter. Additive |
| **S4 planning** | owns `script.py`. A second entry point, not a change to the first |
| **S5 models** | owns `H3ScriptCompiler`. Third dialect. It is the first compiler that makes a provider call of its own, which is why `llm` has no default |
| **S6 orchestrator** | mode is read, not assumed; V10/V11 skipped with a note for a scripted clip |
| **S7 qc** | nothing to change, and that is the finding: `from_photo == to_photo` already exempts the two metrics that would otherwise misfire |
| **S13 pipeline** | routes a scripted clip to `script_compiler`, and raises rather than falling back to the keyframe compiler, which would write an alignment header promising a Picture 2 that does not exist |

---

## Correction, 2026-08-26 — I was wrong about continuity

This CCR first said chaining a scripted film was *"impossible while the two modes stay
exclusive"*. That conflated two different things, and the mistake matters because it wrote off
the one thing the owner's reviewer then asked for first.

What is impossible is chaining on **anchors**. `first_frame`/`last_frame` cannot appear beside a
reference role, so a scripted clip has no anchor and its joins cannot be pinned.

But `reference_video` and `reference_image` are **both reference-family roles**, so they may be
sent together — and `ClipSpec._modes_are_exclusive` already permits exactly that combination
(`reference = self.reference_video is not None or bool(self.reference_images)`). So a scripted
scene CAN take the previous scene's finished video as a continuity reference. That is a weaker
guarantee than an anchor — it constrains the look, not the frame — but it is not nothing, and
`H3ReferenceCompiler.CONTINUITY_DIMENSIONS` was written for precisely it.

The trade is real and is the reason this is a decision rather than an improvement: a scene that
references the previous scene's video cannot be generated until that scene is finished. So
continuity costs the parallelism that one-scene-per-segment buys. The design already has the
vocabulary for that choice — it is a segment.

### What landed instead, and what is still open

Two of the reviewer's notes were about the same failure: *"keep her fully consistent throughout,
the same research coordinator in every scene"* and *"the first scenes should feel like one
continuous film sequence"*. Six independently generated scenes produce six different women.

Landed now, without serial generation:

| Change | Where |
|---|---|
| `TransitionSpec.identity_asset_ids` — the references that fix WHO is in the shot, and a validator that keeps them leading the list | contracts |
| `TransitionSpec.continues_previous` | contracts |
| `plan_scripted_film(identity_asset_ids=, film_asset_ids=)` — film-level references added to every scene, identity first | S4 |
| `H3ScriptCompiler` emits `IDENTITY_LOCK` and `SAME_SCENE_AS_BEFORE` **into the prompt** | S5 |
| `build_scripted_pipeline(identity_names=, film_names=)` | S13 |

**One bug in that work is worth recording, because it survived a commit and reads as correct.**
The first version put the identity instruction only in the message to the *writer* LLM. The
writer and the video model are different models reading different text: telling the writer "keep
the same face" shapes its prose, and shaped prose is not an instruction. H3 only ever sees what
`_assemble` builds. Pinned by
`test_the_identity_lock_reaches_the_VIDEO_model_not_only_the_writer`.

Still open: the `reference_video` form. It needs a serial segment for continuing scenes, a graph
edge on the predecessor's ACCEPTED OUTPUT rather than on its chain frame, and
`_build_clip_spec` passing that path as `reference_video`. Worth doing if the identity lock alone
proves not to hold a character across six scenes — which is a measurement, not a guess.

### One more thing this round exposed

`Capabilities.min_image_px` is 256 and ingest enforces it. A storyboard panel cropped at
818×240 was **rejected** — correctly, and loudly, before anything was spent. Three other panels
raised `ANCHOR_UPSCALED`. Reference art needs normalising to a sane canvas before it is
ingested, and because reference mode pins no frame, padding a look reference is safe in a way
padding an *anchor* is not: on the Dairyco film, anchor padding put blurred bands straight into
the output.

---

## What the second production run proved, 2026-08-26

Six scenes, revised to a reviewer's notes, run end to end through `pfs_pipeline.drive`.
**200 steps in 130 waves, waiting 312 seconds on a real clock.** Then it stopped:

```
blocked: qc/clip-01#2=escalated, qc/clip-03#2=escalated, qc/clip-05#2=escalated
  verdict=repair  severity=degrading  shippable=True
  reasons=['frozen_samples', 'low_mean_motion']
```

**That is the system working, not failing.** Measured on the rejected takes:

| take | median frame-to-frame motion | frozen tail |
|---|---|---|
| scene 2, accepted | 4.36 | 0.00s |
| scene 4, accepted | 11.41 | 0.00s |
| scene 1, rejected | **0.46** | 0.46s |
| scene 3, rejected | **0.72** | 1.58s |
| scene 5, rejected | **0.82** | 0.00s |

Three scenes barely moved. QC measured it, spent one retry, and escalated to a human with the
numbers rather than shipping. `handle_qc` says exactly that and means it: *"Hitting the cap
escalates with the measurement rather than silently continuing — and never silently ships."*
Note `shippable: True` in the escalation — the engine is not claiming the takes are unusable, it
is refusing to make that call itself. **Do not "fix" this into an auto-ship.**

### The fault was in the words, and it is now two craft rules

The reviewer's note was that a character's head movement was exaggerated. The brief was rewritten
to say she *"stays almost still"* — and the model read "still" as **idle time**.

* **Rule 9: never ask for stillness.** To show LESS movement, write SMALL CONTINUOUS movement — a
  hand rising slowly, shoulders settling, a slow breath. Something visible must still be moving
  at the last frame.
* **Rule 10: a thing stopping is not the shot stopping.** The script's scene 5 is *"the chaos
  stops instantly, every window freezes"*. That is a statement about the things in the shot. The
  first fix considered was waiving `no_freeze` for that scene — which would have been F1 wearing
  a creative hat. The right fix is to let the named things hold and say what keeps moving: her
  breath, her eyes, the camera pushing in.

Both are in `H3ScriptCompiler.RULES`, both are pinned by tests, and both name the replacement
rather than only forbidding the mistake — which is the lesson this film keeps re-teaching. On the
Dairyco run, adding *"never cuts"* to a prompt that cut made it **worse**, 11.6× became 14.5×.

### Two smaller findings from the same run

* **`drive` needed both halves of time.** Its first version only slept. On a `ManualClock`
  `now()` does not move, so the deadline stayed in the future and it slept forever — the module's
  own test hung rather than failed, which is worse than failing. It now jumps an advanceable
  clock and sleeps only when it cannot.
* **`drive` must start the job.** `repo.get_job` raises `KeyError` on a job that was never
  started, which is an unhelpful failure for a driver whose whole purpose is to run a film. It
  cost a run before anything was generated.
