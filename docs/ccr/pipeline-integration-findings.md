# CCR — three defects found by wiring the sections to each other

**Filed by:** S13 · Pipeline (the composition root)
**Against:** `src/pfs_analysis/`, `src/pfs_planning/`, `src/pfs_contracts/`
**Status:** PARTLY RESOLVED, 2026-08-20 — **§1 RESOLVED**, **§3 RESOLVED**, **§2 still OPEN**
**Kind:** correctness

| Finding | Status | Bridge |
|---|---|---|
| §1 `PhotoAnalysis.asset_id` parsed from the filename | **RESOLVED** — id is carried | `PipelineContext.analysis_ids` **deleted** |
| §2 no plan path for an unscored film | **OPEN** — owned elsewhere | `stages.NOMINAL_BPM` still stands |
| §3 `.assets` / `.anchors` not 1:1 and nothing says so | **RESOLVED** — `representatives` | none; nothing to delete |

Neither resolved finding needed a change inside `src/pfs_contracts/`, so no further CCR was raised.

Every section had a green suite and none had been proven to fit its neighbours. These three came
out of the first real run, and none of them could have been found by any section alone.

---

## 1. `PhotoAnalysis.asset_id` is PARSED FROM THE FILENAME (the serious one)

`PhotoAnalyzer.analyze(image: Path)` derives the analysis's `asset_id` from the image's filename
stem. Anchors are stored as `{asset_id}_{ratio}.png` per `docs/03 §2`, so analysing asset
`a_1c501cd86d5eb2a1` yields an analysis identified as **`a_1c501cd86d5eb2a1_16x9`**.

`CurationResult.allowed_ids` is then in that space too. So a caller doing the obvious thing —
joining curation's output back to its assets — gets an **empty list**. Not an error. An empty film.
Measured: 8 uploads, 5 dedupe representatives, 5 analyses, 5 allowed ids, **0 joined**.

This is the same failure family as the EXIF orientation bug and clip 19b's phantom plaque:
**identity inferred instead of carried.** A photo's id should be passed in, not recovered from a
path that some other section chose the shape of.

**Minimal change.** `analyze(image, *, asset_id: str | None = None)` — when given, it is used
verbatim; when absent, current behaviour. Additive, and the caller that knows the id is the caller
that has it.

**Local bridge meanwhile.** `PipelineContext.analysis_ids` maps analysis id -> ingest asset id, and
`_story` maps back before use. **Delete when `analyze` accepts an id.**

### VERDICT — RESOLVED, 2026-08-20

Implemented as filed, and the bridge is gone.

* `PhotoAnalyzer.analyze(image, *, asset_id: str | None = None)` — used verbatim when given,
  filename stem when not, so every existing caller is unchanged. `analyze_corpus` now also takes a
  `{asset_id: image}` **mapping**, and `AnalysisStage.run` passes it through: leaving the entry
  point one call up unable to carry an id would have left the same trap for the next caller.
* `pfs_pipeline.stages._understand` passes the ingest asset id. `PipelineContext.analysis_ids` is
  **deleted**, and so is `_story`'s translation — that join is now
  `analyses[asset_id] for asset_id in curation.allowed_ids`.
* The id was not only the row's own label: `schema._coerce_people` stamps it into the placeholder
  descriptors V8 compares, so `a_1c50_16x9 person 1` was reaching the identity check.

**What proves it.** `tests/pipeline/test_integration.py::test_curation_output_joins_back_to_its_assets`
asserts the join that returned an empty list, and
`::test_an_analysis_is_identified_by_its_ingest_asset_id` pins the id space including the
descriptors. Mutation-checked rather than assumed: dropping `asset_id=item_key` from `_understand`
makes **every** test in `tests/pipeline/` fail, because the `pipeline` fixture itself then dies in
`_story` with "curation allowed no photos" — the empty film is now a loud failure at the seam.
Unit-level: `tests/analysis/test_vlm.py::test_a_passed_asset_id_is_used_verbatim_over_the_filename`,
`::test_a_passed_asset_id_reaches_the_placeholder_descriptors`,
`::test_analyze_corpus_carries_the_ids_when_given_a_mapping`. The pre-existing test asserting the
stem was **kept and renamed** to `test_analyzer_falls_back_to_the_filename_stem_as_the_asset_id`:
it encoded a fallback that is still correct, not the defect.

---

## 2. There is no plan path for a film with no music track

`PlanRequest.beat_grid` is required, and `pfs_planning.beats` rejects `bpm <= 0` outright. So a
film without a track cannot be planned at all — while `docs/01 §8` warns that a product "can't rely
on the user always having one", and the reference film's own song was added externally after the
15-second bumper.

**Minimal change.** Either `beat_grid: BeatGrid | None` with the planner falling back to duration
quantisation alone, or an explicit `BeatGrid.unscored()` constructor that the beat logic recognises
and skips. The second is probably better: it makes "there is no tempo" a value rather than an
absence, so no call site has to remember the None case.

**Local bridge meanwhile.** `stages.NOMINAL_BPM = 120.0`, named so nobody mistakes it for a
measurement. **Delete when an unscored film can be planned.**

---

## 3. `IngestReport.assets` and `.anchors` are not 1:1, and nothing says so

`.assets` is every accepted upload; `.anchors` is one per **dedupe representative**. Measured: 8
assets, 5 anchors, and the three un-anchored ids were exactly `dedupe.duplicate_ids`.

Not a bug, but an easy and expensive thing to get wrong: a consumer iterating `.assets` to analyse
photos pays for a VLM call per redundant photo and then hands the planner the same photo twice. No
requested change beyond saying so on `IngestReport` — a docstring line and, ideally, a
`representatives` property that makes the intended iteration obvious.

### VERDICT — RESOLVED, 2026-08-20

Dedupe behaviour is untouched; only the shape is now honest. On `IngestReport`
(`src/pfs_ingest/models.py`):

* The class docstring states the relationship and the cost of getting it wrong, and says which
  collection to iterate for which question.
* `representatives` -> the assets that HAVE an anchor, in `assets` order. **Defined by the anchors
  actually produced, not by subtracting `dedupe.duplicate_ids`** — so it stays true if a
  representative's anchor fails to be produced at all, which is the case a subtraction would get
  silently wrong.
* `anchor_by_asset` -> `asset_id -> Anchor`, and `unanchored_ids` -> the complement, so "why is
  this photo not being analysed?" is answerable from the report.

**What proves it.** `tests/ingest/test_pipeline.py::test_representatives_are_the_assets_that_have_an_anchor`
measures the claim rather than restating it: on a 3-upload drop with one near-duplicate,
`assets - representatives == dedupe.duplicate_ids == unanchored_ids`.
`::test_representatives_are_in_assets_order` pins the ordering, since per-photo work downstream
must be ordered the same way twice.

**Not done, deliberately.** `pfs_pipeline` still iterates the orchestrator's per-asset schedule
rather than `representatives` — the orchestrator schedules stage ② per accepted asset and
`_understand` returns `NOT_SELECTED` for an unanchored one, which is the same set by a different
route and is what makes a deduped photo a reportable outcome at Gate A rather than a silent
absence. The accessor is for consumers that iterate the report directly.

---

## 4. Not a defect: the planner refuses a synthetic corpus, correctly

Worth recording so nobody "fixes" it. With synthetic photos the planner raises
`PlanningInfeasible: no device fits these two photos at all`, which is precisely what
`planner.py:72` documents ("a corpus with nothing in it: bare rooms in one setting support only a
whip pan"). Varying settings and object labels was not enough.

**The fix is a better fixture, not looser planning** — the real 148-photo corpus is on this
machine. A planner that accepted a corpus it cannot route would produce exactly the PowerPoint
dissolve this project exists to avoid. `tests/pipeline/test_integration.py` skips with this reason
rather than lowering the bar.
