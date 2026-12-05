# CCR — one flag answered two questions about a film, and the anchor ratio nobody checked

**Filed by:** the 2026-08-27 ClientCo keyframe round — a six-scene 4:5 teaser built from
target frames an author rendered, run one scene at a time against the live MiniMax H3 API
**Against:** `src/pfs_orchestrator/plan.py`, `src/pfs_orchestrator/graph.py`,
`src/pfs_orchestrator/ports.py`, `src/pfs_pipeline/compose.py`,
`src/pfs_models/minimax/adapter.py`
**Status:** **APPLIED** — all four changes additive, no `CONTRACT_VERSION` bump
**Kind:** two assumptions that were complete for the films the system was built from, and one
capability that was never enforced

Companion to `a-prop-can-arrive-without-a-hand-to-carry-it.md`, filed the same day from the same
round. That one is about a sentence. These are about the shape of a film.

---

## 0. What arrived that the design had never seen

An author supplied **six rendered target frames in film order, at 1122x1402 (exactly 4:5)**, two
of them a start/end pair for the first scene. That is neither of the two routes the system knows:

| | route the system knew | what arrived |
|---|---|---|
| photo film | discover the film from photographs | order, lengths and joins already decided |
| scripted film | author wrote scenes, generate in reference mode | frames, so generate in **keyframe** mode |

Both existing routes are internally consistent. The new case takes one half from each, and every
finding below is a place where the two halves had been welded together because nothing had ever
pulled them apart.

---

## 1. `FilmPlan.scripted` answered two questions at once

`scripted` decided **which stages run** *and* **which generation mode is used**:

* `build_job_graph` read it to choose between a graph with UNDERSTAND / CURATE / STORY /
  BEAT_GRID and one without;
* `handlers._build_clip_spec` read `TransitionSpec.is_scripted` to choose `GenMode.REFERENCE`
  over `GenMode.KEYFRAME`, and `translate_plan` derived the film flag from that same property.

A film of supplied frames answers *"already decided"* to the first and *"keyframe"* to the
second. One flag cannot say both. Left alone, the graph built the discovery stages and
`stages._story` called `FilmPlanner.plan` — **overwriting the very route the author supplied.**

The first run died at `understand/...` before that could happen, and only because the composition
root passed an `_Unused` vision guard rather than a working provider. A wired provider would have
re-planned the film silently and produced a plausible teaser in the wrong order.

**Applied:** `FilmPlan.pre_planned: bool = False`, plus `FilmPlan.discovers_its_route` so the
graph asks its question once instead of testing two flags in two places. `translate_plan` gained
a `pre_planned` parameter — it **cannot** be inferred from the clips, because a pre-planned film's
clips are indistinguishable from a discovered film's, which is the whole point. A validator
refuses a plan claiming both flags: they both mean "the author decided" but they decided
*different things*, and such a plan has no single generation mode.

Deliberately unchanged: the chaining decisions at `graph.py` lines ~258/275/293 still key on
`scripted`, not on the new condition. A pre-planned film **does** chain and **does** get
CHAIN_FRAME steps. GATE A still runs — `CLAUDE.md` rule 8 gets no exemption for frames that
arrived pre-rendered, and a supplied set is no more trustworthy than a discovered one.

---

## 2. Every film was 16:9, and no code said so out loud

`AnchorFormat` defaults to 2560x1440 and ingest forces **every** anchor to it. The file name says
`_16x9`; `Workspace.anchor` and `Workspace.ensure_anchor` each independently defaulted
`ratio="16x9"`.

So a 4:5 film had its frames cropped to 16:9 at ingest, and keyframe mode then correctly
inherited 16:9 from the crop. **Two paid takes came back 2560x1440 with no black bars.** The
picture was faithful — sage-green shirt, the CLINICAL RESEARCH UNIT signage, all seven document
titles legible — and the shape was wrong. Nothing in the report said so; the ratio was only found
by measuring the delivered file.

The ratio was never actually hardcoded. `AnchorFormat` has always been a parameter. What was
missing is that **a film's output ratio is one fact and it lived in three places**, so setting
ingest's `fmt` alone left the orchestrator addressing `{asset_id}_16x9.png` — a file ingest never
wrote — and `ensure_anchor` would then write an eleven-byte `b"PNG-ANCHOR:"` placeholder and the
model would be sent that.

**Applied:** `Workspace.anchor_ratio: str = "16x9"`, used as the default by both methods, plus an
`anchor_ratio` parameter on `build_runtime`. One place per film. Verified end to end: with
`AnchorFormat(width=1152, height=1440, name="4x5")` the materialised anchors measure
**1152x1440, ratio 0.8000**, and the delivered clip came back **1440x1792** — 4:5, zero black
bars, 100% of the frame usable.

**Not applied, and worth a decision:** nothing ties `IngestPipeline.fmt.name` to
`Workspace.anchor_ratio`. They are two strings a caller must keep equal, and disagreement is
punished with a silent placeholder rather than an error. `materialise_anchors` is the one function
that sees both and could refuse.

---

## 3. `ratio_from_anchors` was documented and never enforced

`Capabilities.ratio_from_anchors` has said *"True => anchors must share one aspect ratio"* since
S1 wrote it. **No code checked it.** Keyframe mode sends `ratio: "adaptive"` and the output
inherits the anchors' shape, so a mismatched pair means the vendor picks one and silently
reframes the other — again with no black bars to give it away.

This is the check that would have caught §2 on the first attempt, pre-spend, for free.

**Applied:** `MiniMaxH3Adapter._anchor_ratio_problems`, called from `_reject_locally`. Tolerance
1%, because a real anchor pair is rounded to multiples of 32 by whoever rendered it — 1152x1440 is
0.8000 and 1440x1792 is 0.8036, the same 4:5 by intent. It catches 16:9 against 4:5, a 122%
difference. Unreadable dimensions return **no problem**: refusing a paid call over our own
inability to measure is worse than the flaw, and silence here means "not checked", never "checked
and fine".

---

## 4. QC reads two frames of one scene as a scene change

`metrics.dissolve._is_scene_change` is `spec.from_photo != spec.to_photo`, and a scene change with
no occluder is **BLOCKING**. That inference is right for a discovered photo film, where two photos
really are two places. Here the two frames are two *moments in one room* — same desk, same chair,
same woman — and there is nothing to occlude. The first paid take earned a blocking
`occluder_missing` on correct work, which is the failure mode `CLAUDE.md` names outright: an
engine that rejects correct work is worse than one that lets a flaw through.

**No code change, and that is the finding.** `DeviceFamily.CONTINUOUS_TRAVEL` already carries the
exemption, in the metric's own words: *"a continuous move through one space is allowed to have no
occluder — that is what a travel or walk-through IS. Its risk is a visible seam, not a blend, so
it is degrading."* Naming the family correctly dropped the severity from blocking to degrading and
turned `shippable: False` into `shippable: True`.

So the vocabulary was sufficient and the *spec* was wrong. Recorded here anyway, because the next
person to build a keyframe film from supplied frames will reach for `ACTION_DRIVEN` for the same
reason I did — the clip is driven by an action — and will pay a blocked take to learn otherwise.
**Ask:** say this in `docs/04` where the family is described, not only in the metric's comment.

---

## 5. Two measurements worth keeping

Both from scene 1, same anchors, same intent, prose differing only as noted.

| | mean motion | frozen samples | frozen tail | shape |
|---|---|---|---|---|
| `SMALL`/`SLOW` pull-out, prop "still moving" | 10.67 | 0 | 0.00s | 2560x1440 (wrong) |
| `MEDIUM`/`MODERATE`, prop "spinning and tumbling quickly" | **14.63** | 0 | 0.00s | 1440x1792 (right) |

`MEAN_MOTION_MIN` is 15.0, so the accepted take still misses the bar by 2.5% — with **zero**
frozen samples and a median of 14.44, meaning the motion is spread evenly rather than
front-loaded. The threshold was fitted on a film of wipes and large camera moves; a quiet office
interior is a different kind of shot.

**The bar was not moved,** and must not be: 15.0 separates clip_14's 41%-frozen 13.19 from clean
clips at 25.7-32.7, and refitting it to this clip would blind the metric that catches the exact
defect the reference user praised a contact sheet for hiding. **Ask:** if quiet-interior films
become common, the threshold needs a *per-device-family* form, not a lower single number.
