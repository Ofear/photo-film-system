# PFS — Acceptance Criteria

**The single place acceptance is defined.** Every criterion has a stable ID, a measurable pass condition,
and a source of truth. If a design decision changes, **this file changes with it** — a criterion that no
longer matches the design is worse than no criterion.

Referenced from: `08 §3` (per-section done), `08 §5` (tiers), `09 §1` (milestone exits).

---

## 0. Rules for this file

1. **Measurable or it doesn't count.** "Looks good" is not a criterion. Every row states a number, a
   verdict match, or a reproducible observation.
2. **IDs are stable.** Never renumber; append and mark superseded.
3. **Every criterion names its fixture.** If it can't be tested against `fixtures/`, say what it needs.
4. **When the design changes, update this file in the same change.** Drift here silently invalidates the
   whole acceptance story.

---

## 1. Tier 1 — Contract conformance (per section, continuous)

| ID | Criterion | Owner |
|---|---|---|
| AC-C-01 | Every protocol in `contracts/protocols/` has a fake that passes its own conformance suite | S1 |
| AC-C-02 | Every leaf type in the `02 §7` inventory is defined; no signature references an undefined name | S1 |
| AC-C-03 | `TransitionSpec` validation rejects **V1–V9** at plan time and **defers V10–V11** to pre-submit | S1 |
| AC-C-03b | Every contract type is immutable; a repair returns a new re-validated object rather than mutating in place, so the planner's original proposal survives for the ledger | S1 |
| AC-C-03c | Prop/claim presence (V10, V11) matches on **word tokens, never characters** — `hand`≠`handbag`, `cow`≠`cowboy hat`, while `milk carton` still matches `cardboard milk carton` | S1 |
| AC-C-04 | `openapi.yaml` validates and generates a working TypeScript client | S1 |
| AC-C-05 | No section has edited files outside its own package (checked by the review agent) | all |
| AC-C-06 | Every public function in a section has a test; no cross-boundary `TODO` | all |
| AC-C-07 | Each real implementation passes the same conformance suite as its fake | all |
| AC-C-08 | Adding a member to a `runtime_checkable` Protocol is treated as **breaking, not additive** — `isinstance` compares the whole member set, so a member with a body still drops every existing implementation (`tests/test_vision_bytes.py`). A consumer needing a different input shape gets its own protocol (`FrameInspector`, `BytesVisionProvider`) | S1 |
| AC-C-09 | **An id is carried, never re-derived from a path or filename.** A section that identifies a row accepts the id from the caller who owns it; a filename-derived id is a fallback at most, and never the only route. Measured by `tests/pipeline/test_integration.py::test_curation_output_joins_back_to_its_assets` — the join that returned an empty list, and therefore an empty film, when `PhotoAnalysis.asset_id` came from an anchor named `{asset_id}_{ratio}.png` (`docs/ccr/pipeline-integration-findings.md` §1) | all |
| AC-C-10 | **Two collections a consumer will assume are 1:1 either are, or say they are not on the type.** Where they differ, the report exposes the intended iteration as an accessor and a test measures the difference rather than describing it — `IngestReport.representatives` / `unanchored_ids`, pinned by `tests/ingest/test_pipeline.py::test_representatives_are_the_assets_that_have_an_anchor` (`assets - representatives == dedupe.duplicate_ids`). A mismatch here costs a paid VLM call per duplicate and hands the planner the same photo twice | all |

**AC-C-04 cannot be measured as written in this environment, and that is a fact about the machine,
not a pass.** `registry.npmjs.org` resolves to `::1` and refuses connection, and the configured
registry does not resolve at all, so no code generator can be installed and there is no `tsc`.
The measurable form here is **AC-C-04b: the committed client covers every path and response shape
in `openapi.yaml`, checked by a test that reads the document and compares** — a generator that
cannot be run proves nothing either way. Node 22's `--experimental-strip-types` runs the client's
tests but does **not** type-check it, so the coverage test is the only real evidence; do not let
the presence of type annotations imply a typecheck happened.

---

## 2. Tier 2 — Golden verdicts (the fixture corpus)

The reference film gives ~35 generations with **known human verdicts**. Reproducing them is the strongest
signal available that the system encodes real judgement rather than plausible-looking rules.

| ID | Criterion | Fixture |
|---|---|---|
| AC-G-01 | Every clip the user **rejected** is rejected, **for the documented reason** — not merely rejected | clips 11, 12, 13, 14b, 14c, 16, 19, 22, 22b, 23, take_A |
| AC-G-02 | Every clip the user **accepted** is accepted | the 23 shipped clips |
| AC-G-03 | **The vapour exception passes**: `clip_22c` peaks far below cloth's 213 — recorded as 201, and 197.5 when re-measured at the QC analysis basis (fps=6, 320×180 greyscale) — and must **PASS** coverage. Judged on progressive build-up, never on peak | `clip_22c` |
| AC-G-04 | The two deliberately-kept flawed clips are accepted as `degrading`, not rejected | `clip_14` (41% frozen), `clip_16b` (0.67s black) |
| AC-G-05 | The end card's frozen tail is **not** flagged (`role == END_CARD` suppresses freeze metrics) | `clip_23b` |
| AC-G-06 | Headless-people detection catches the 0.8s defect | `clip_11` |
| AC-G-07 | Non-kosher content is caught by **output** verification, not just prompt constraints | `clip_14b` |
| AC-G-08 | Curation excludes 100% of the known-exclusion list, zero false negatives | image139/140/141, 122, 1–7, 50, 52 |
| AC-G-09 | Curation selects ≥80% of the photos the human actually chose | the 23-photo route |

**AC-G-01 is stricter than it looks.** Rejecting for the wrong reason means the metric is coincidentally
right and will misfire on new material. The reason must match.

**Overfit guard:** hold two rejected clips out of S7's development set entirely; they are only run at
acceptance. A detector tuned to five known-bad clips is not a detector.

---

## 3. Tier 3 — M1 exit (the pipeline works)

| ID | Criterion | Pass condition |
|---|---|---|
| AC-M1-00a | **Intake produces upright anchors** | mixed-orientation input yields 16:9 2560×1440 anchors, upright, with **no EXIF orientation tag left on the artifact**. Rotation direction is asserted, not just aspect ratio — an asymmetric probe image proves the anchor was turned the right way (`tests/ingest/`) |
| AC-M1-00b | Anchor verified on the artifact, not the intent | verification reads the file **back from storage** and checks it by content, not only by shape (`test_anchors.py::test_verification_rejects_content_that_is_not_the_rendered_crop`) |
| AC-M1-00c | Dedupe separates re-takes from distinct photos | near-duplicates collapse across resize + brightness + re-encode; unrelated photos from the same shoot do not (`test_dedupe.py`: 7 real transitions kept apart, 5 re-takes collapsed) |
| AC-M1-00d | Crop damage blocks; whole-face loss reports | a crop slicing a face or clipping on-image text is **rejected**; a face dropped *whole* is **reported, not blocked** — the `image47` trade-off that shipped (`test_pipeline.py`, `test_anchors.py`) |
| AC-M1-01 | Curation on the reference corpus | 100% of exclusions caught (= AC-G-08) |
| AC-M1-02 | Route + segmentation | segment boundaries at natural hard cuts; **V7** satisfied (no family within 3 clips, none > 35%) |
| AC-M1-03 | **Join quality, chained mode** | join **< 4.0** and brightness drift **< 2.8** on ≥90% of clips. The reference film scores 100% on both; at the earlier 2.5 it scored 67% on drift, i.e. the criterion could not be met by the artifact it was derived from |
| AC-M1-03b | **Join quality, parallel + auto-repair mode** *(optional, gated)* | the known-bad 06–09 joins (measured **12.0–12.9**) reach **< 4.0** after auto-repair. **MEASURED 2026-08-19 — DOES NOT PASS: 1 of 5 joins lands under 4.0** (9.94→4.46, 10.51→4.02, 12.65→5.47, 15.25→6.60, 9.08→3.55; a 55–62% reduction throughout). Not a search limit — widening from 375 to 2500 candidates per join moves results < 0.15. The residual is content that genuinely differs, so the hybrid's premise that the mismatch is *"geometric and photometric, not semantic"* does not hold for these clips. **Chaining stays the default, as `01 §2` already prescribes.** The defect *model* is vindicated though: given only two frames the estimator independently recovered a horizontal-only ~1.25% widening, and `Dairyco-2026.kdenlive` carries exactly 7 hand-applied `frei0r.scale0tilt` filters on exactly clips 05–09 with Scale X 1.010–1.030 and Scale Y at unity — verified. Note the human did not make these joins invisible either; he shipped them |
| AC-M1-04 | QC golden verdicts | all of Tier 2 |
| AC-M1-05 | First-attempt pass rate on a **fresh** photo set | **≥ 50%** (target 65% by M3) |
| AC-M1-06 | Resumability | worker killed mid-run resumes with **zero** duplicated spend |
| AC-M1-07 | Balance exhaustion | simulated 402 pauses the job cleanly mid-chain; no orphaned reservation |
| AC-M1-07b | Reservation self-recovery | a crashed worker's reservation expires and releases on its own, restoring available balance with a `release` row noted *reservation expired* (`tests/api/test_paths_jobs.py`) |
| AC-M1-08 | **Assembly needs no manual repair** | output plays end-to-end: no 1-frame stalls, no per-clip crop/scale/brightness fixes. **Measured:** at every cut, the mean absolute difference between the frames either side is **> 0.10** at the analysis basis (greyscale, 320×180). A duplicated frame measures 0.000 through an H.264 re-encode; the tightest genuine join in the reference film measures 0.129. A stall is invisible in any still, so this needs a number — S8's assembly of the reference timeline: 24 joins, tightest 0.127, **zero stalls** |
| AC-M1-08b | **Cut points verified by frame identity, never by a scene detector** | at each item's start the film's frame is compared with the planned source frame and its neighbours; the planned frame must be the closest match. Where consecutive source frames are indistinguishable at the noise floor (~1.5 for a re-encoded 2.5K frame) the cut is **ambiguous**, not a pass or a fail. Reference: 21 of 24 exact, 3 ambiguous (`clip_04`, `clip_20`, `clip_21` — all cut on near-static content), 0 misplaced. **A diff-peak detector finds only 2 of the 24 cuts, and that is the system working:** a chained join measures 2.1–4.2 against a median in-clip diff of 7.0, so the cut is quieter than the motion inside the shots. Recorded because it will otherwise be attempted again |
| AC-M1-13 | **Ambience continuity** | after normalization the integrated-loudness step across every join is **< 3 LU** and the count of audible steps (> 3 LU) is **zero**; items with no audio contribute no step. `docs/01 §8` calls the discontinuity *guaranteed* and no criterion graded it. Reference: max step **23.3 LU → 1.9 LU**, audible steps **18 → 0** |
| AC-M1-09 | Ledger completeness | exactly one `ledger_generation` row per generation, billable or not |
| AC-M1-10 | Stall handling | `queued` stall → cancelled + resubmitted; `running` stall → duplicate absorbed, not billed |
| AC-M1-11 | Pre-spend validation is free | a V1–V9 violation costs **zero** model spend |
| AC-M1-12 | Deferred validation repairs itself | a V10 violation at submit time auto-repairs to a frame-edge entry and proceeds |

**AC-M1-08 is the criterion that matters most.** It is the original complaint in the user's own words:
*"those tiny things make the work longer and not just put one after another and play."* Everything else can
pass while the product still fails if this one doesn't.

---

## 4. Tier 4 — M2 exit (it's a product)

| ID | Criterion |
|---|---|
| AC-M2-01 | An external user completes a film unaided |
| AC-M2-02 | Unit cost per delivered film is **measured from the ledger**, not estimated |
| AC-M2-03 | Gate A and Gate B are exercisable, rejectable, and resumable after days of pause |
| AC-M2-04 | Quote accuracy: actual credits within **±20%** of the Gate B estimate on ≥80% of films |
| AC-M2-05 | Concurrent generation cannot oversell credits (proven under parallel-request test) |
| AC-M2-06 | No generation possible without active subscription + sufficient available balance |
| AC-M2-06b | Free access ends **exactly** at Gate B: every operation up to and including `getStoryboard` succeeds with no subscription and a zero balance, and `approveStoryboard` / `createJob` / `regenerateClip` all return 402 with the shortfall (`tests/api/test_paywall.py`) |
| AC-M2-07 | One job produces one coherent trace across all stages |
| AC-M2-08 | Per-clip regeneration works and is correctly billed |
| AC-M2-09 | Hard delete purges originals, anchors, generations, renders **and** warehouse rows |
| AC-M2-10 | Concurrency is a **plan** gate, not an entitlement gate: a submission beyond `plan.max_concurrent_jobs` is refused **422** (`plan.concurrency`), not 402 — the account is entitled, the plan is not |
| AC-M2-11 | Every historical ledger row's `balance_after` is reproducible from the rows before it; no sequence of reserve/release/consume/refund/expiry makes either fold disagree with the events |
| AC-M2-12 | Both gates are **rejectable**: `reject: true` on Gate A returns the project to `ingesting`, on Gate B to `planning`, and neither costs credits — no reservation exists before Gate B approval |
| AC-M2-13 | The Gate B ceiling shown to the user **changes with the attempt cap they select**, and the screen states whether the figure is the server's or was recomputed client-side. A quote the client invented while implying it was the server's is worse than either option (`web/tests/clips-and-adapter.test.ts`, `web/tests/screens.test.ts`) |
| AC-M2-14 | **No charged action can be confirmed without its credit cost shown first.** The regenerate dialog's confirm button names the amount and is **disabled** when the cost is unknown, rather than defaulting to a guess (`web/tests/screens.test.ts`) |
| AC-M2-15 | **An escalation can be cleared for free.** `accept_as_is` and `drop_clip` both resolve a paused job without generating; the only-charged-path state that preceded them made the user pay to say "this is fine", against AC-G-04's own precedent (`resolveEscalation`) |
| AC-M2-16 | A job is **reachable after a reload**: given only a project, the running job's progress, per-clip previews, live spend and escalations are retrievable with no client-side memory (`Project.current_job_id`) |
| AC-M2-17 | **The storyboard is editable before it is approved.** The user can reorder the photos and choose the transition for any join, and `getStoryboard` → edit → `getStoryboard` returns the user's route, not a re-planned one. Owner decision, 2026-08-20. **HTTP surface done** (2026-08-20): `PUT /projects/{projectId}/storyboard` (`editStoryboard`), `tests/api/test_paths_storyboard_edit.py` |
| AC-M2-18 | **A user's transition choice is honoured even when a rule objects.** Picking a device V7 or V8 would reject shows the warning with its evidence ("this erased every head for 0.8s in clip 11"), takes one **Understood**, and proceeds. No choice offered in the UI is unselectable. On the wire: `ClipPlan.advisories` carries each finding's `evidence` from `RULES`, `ClipPlan.needs_acknowledgement` says whether an Understood is outstanding, and `Storyboard.devices` is served **unfiltered** — `banned` marks the loudest warning, never an unselectable row |
| AC-M2-21 | **Saving a storyboard edit re-quotes the film.** A transition can change a clip's duration, and duration is what a clip costs, so `editStoryboard` returns the quote re-priced from the route the user now has — by the same `Quoter` `getStoryboard` uses, and the figure a later read shows. A screen that let the user rearrange the film and kept showing the old ceiling would be quoting a film they no longer have, and the ceiling is the number they are asked to agree to (`test_saving_an_edit_re_quotes_the_film`) |
| AC-M2-22 | **Editing is free, and it closes at Gate B approval — not before, not after.** Reordering and re-choosing transitions never touch the entitlement gate: charging for the screen where a user fixes a plan before buying it would put a paywall in front of the disagreement (`AC-M2-06b`). But once Gate B is approved, an edit is refused **409**: the approved ceiling was priced from that exact route, so a still-free write afterwards would change the film the user is committed to buying without re-quoting it. Rejecting Gate B costs nothing and reopens the editor (`test_editing_stops_at_gate_b_approval`) |
| AC-M2-23 | ✅ **Done** (2026-08-20). **The expected figure never exceeds the ceiling shown beside it.** `expected_credits` folds in `min(historical retry factor, retry_budget_per_clip)` — a film cannot average more attempts per clip than the user permitted, and the residual is not deferred spend because hitting the cap *escalates* rather than continuing (`docs/06 §5.2` ①, AC-M2-15). Measured before the fix: a cap of 1 quoted 64 credits against its own ceiling of 40, and a cap of 1 is the consumer tier's by design (`docs/09 §3b`). `Quote.retry_factor` reports the **effective** factor so `expected` stays reproducible from the two fields the client is given, which is what AC-M2-13 leans on (`test_the_expected_figure_never_exceeds_the_ceiling_it_is_shown_beside`, `test_expected_is_reproducible_from_the_two_fields_the_client_is_given`) |
| AC-M2-19 | ✅ **Done** (2026-08-20). **The planner never dead-ends the user.** Where it previously raised `PlanningInfeasible`, it proposes its least-bad device flagged as a warning and lets the storyboard editor resolve it. A route with no legal device is a warned plan, never an error the user cannot act on |
| AC-M2-20 | ✅ **Done** (2026-08-20) — measured: 23 clips, 5 families, largest share 26%, zero flagged clips (`test_the_default_route_is_worth_accepting_unedited`). **The default route is worth accepting unedited.** With no edits, the proposed plan uses ≥4 device families and no family over 35%, on the reference corpus — because a screen nobody can accept as-is is a screen that has to be hand-driven 24 times |

**AC-M2-17 to AC-M2-22 are the owner's answer to the routing problem** (2026-08-20). Asked whether the
planner should reorder photos or lean on cuts, the answer was *neither by itself* — let the user choose,
in a UI section before generating. That reframes the planner from decider to proposer, which is the same
move the policy reversal made: **keep every detector, change only the verdict.** AC-M2-19 is the part
that is easy to under-build — an editable screen is worth little if the planner can still refuse to
produce anything to edit. Filed as `docs/ccr/planning-identity-change-routes-are-unplannable.md`.
AC-M2-21 and AC-M2-22 are the two things the HTTP surface forced into the open: an edit is a *re-plan*
(so it re-prices), and a free write sitting next to a paid gate needs a stated end (so it stops at
approval). The API's re-plan port and the device catalogue it serves are
`docs/ccr/api-storyboard-editing-needs-a-replan-port.md`.

**AC-M2-05 is proven at two levels** — racing `CreditService.reserve` *and* racing `POST /jobs` — because a
route can reintroduce the gap the service closed by checking and reserving in two separate calls.

**AC-M2-04 exists because billing is attempt-based** (`06 §5`). A systematically low quote is how
pass-through pricing turns into churn, so quote accuracy is an acceptance criterion, not a metric.

---

## 5. Tier 5 — M3 exit (the loop compounds)

| ID | Criterion |
|---|---|
| AC-M3-01 | First-attempt pass rate improves measurably as the ledger grows — the learning loop is real |
| AC-M3-02 | Router selects by measured pass-rate-per-device-family, not by static config |
| AC-M3-03 | Model drift is detected from the ledger before a user reports it |
| AC-M3-04 | An accepted take is reusable as a style reference and measurably reduces look drift |

**AC-M3-01 is the thesis test.** If it never passes, this is a wrapper around a video API, not a product.

---

## 6. Explicitly out of scope for acceptance

Not measurable yet, and pretending otherwise would be false confidence:

- **Cut-to-beat music sync** — unvalidated; the reference film's song was added manually, so there is no
  fixture for it (`09 §4`).
- **Subjective "is it a good film?"** — no metric. The proxy is user regeneration rate (`07 §5`), which
  measures where QC and taste disagree.
- **Bumper/end-card templating** — undesigned.
- **Vertical/square output** — undesigned.
