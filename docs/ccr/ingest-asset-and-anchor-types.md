# CCR — ingest: no asset, anchor or image-geometry types in the contract

**Filed by:** S2 · Ingest & Anchors
**Against:** `src/pfs_contracts/`
**Status:** **RESOLVED IN FULL.** §4 and §6 first (commit 5970ecc), §1–§3 after S8 and S10 had
stated their needs (commit e36778f). Details per section below.

- **§4 — `VisionProvider` is Path-only: RESOLVED, but NOT as proposed.** The suggested "additive"
  fix of adding `analyze_bytes` **to** `VisionProvider` is **breaking**, and this was verified
  rather than argued: `VisionProvider` is `@runtime_checkable`, `isinstance` compares the whole
  member set, and a member *with a body* still makes `FakeVisionProvider`, `LLMVisionProvider` and
  `CachingVisionProvider` fail their own conformance suites. Instead, and following the precedent
  `FrameInspector` already set for S7's identical complaint: a separate `BytesVisionProvider`
  protocol plus a free function `analyze_image(provider, image: Path | bytes, schema)` that routes
  each provider through its native shape and falls back to a suffix-sniffed temp file. Nothing
  existing changed, so nothing existing broke. **S2: delete the scratch-PNG fallback in
  `pfs_ingest.features.VisionFeatureSource` and call `analyze_image` instead.** Applied with
  `tests/test_vision_bytes.py` (10 tests), and the general rule recorded as **AC-C-08**.
- **§6 — missing ingest acceptance criteria: RESOLVED.** S2 was right that they were absent and
  right not to edit `docs/10` itself. Adopted as **AC-M1-00a–00d**, with 00a strengthened: the
  criterion now requires the *rotation direction* to be asserted, since checking the aspect ratio
  alone passes an anchor rotated the wrong way.

**§1–§3 RESOLVED.** Promoted to `pfs_contracts.domain.assets` unchanged, as S2 proposed: `Box`,
`FeatureKind`/`AnchorFeature`, `AnchorFormat` + `ANCHOR_16X9`, `NormalizedAsset`, `CropPlan`,
`Problem`, `AnchorVerification`, `Anchor`. All 128 ingest tests passed unchanged against the
promoted types, which is the evidence that this was a move and not a redesign — S2 was right that
writing them against `docs/03` in the first place would make this cheap.

Both conventions are frozen in the module docstring and pinned by `tests/test_assets.py` (11
tests), because both fail silently rather than raising: **boxes are always in displayed
(post-orientation) coordinates**, and **a feature with no box is unverifiable, never satisfied**
(`AnchorFeature.verifiable`, `Anchor.unverifiable_features`).

Not promoted, and this was the one departure from the request: `RawAsset` carries upload bytes no
other section ever holds, and `DuplicateGroup`/`DedupeReport`/`IngestReport` describe one ingest
*run* rather than naming something sections pass to each other. Promoting those would have put one
section's process vocabulary into a shared file. They stay in `pfs_ingest.models`, which
re-exports everything so existing imports keep working.

*Superseded status, kept because the delay was deliberate and worth being able to justify: this
was DEFERRED to Wave 2 on the grounds that `Problem`/`Severity` was genuinely shared but `Box`,
`AnchorFeature`, `NormalizedAsset` and `Anchor` were a whole geometry vocabulary with exactly one
consumer at the time — S8 needed frame geometry and S10 needed the anchor shape for Gate A, so
designing from one section's view risked baking in a shape two more would work around. In the end
the shape S2 proposed survived both consumers unchanged, so the deferral cost nothing and bought
the confidence.*

**Protocol:** `docs/08 §1`. S2 has not edited `pfs_contracts/`.

## 1. What is missing

`docs/03-DATA-MODEL.md §1` specifies the `asset` and `asset_analysis` rows (including
`phash`, `exif_orientation`, `face_boxes`, `on_image_text`) and `§2` specifies the
`anchors/{asset_id}_{ratio}.png` key. None of it exists as a contract type: `pfs_contracts`
covers the *generation* half of the pipeline (`ClipSpec`, `TransitionSpec`, `TaskRef`, …) and
stops before intake.

Concretely absent:

| Type | Needed by | Consumed by |
|---|---|---|
| `Box` (pixel rectangle) | S2 crop/verify | S3 (`face_boxes`), S7 (contact sheets), S10 (Gate A overlay) |
| `AnchorFeature` (face/text + geometry) | S2 verify | S3 emits it, S10 renders it |
| `NormalizedAsset` (the `asset` row) | S2 | S3, S4, S9, S10 |
| `Anchor` + `AnchorFormat` | S2 | S4 (ratio must match per `ratio_from_anchors`), S5 (payload) |
| `AnchorVerification` / a generic `Problem` | S2 | S10 Gate A, S12 |

## 2. Why it matters beyond S2

`AnchorFeature` and `Box` are a **shared vocabulary, not S2 internals**. S3 produces the face
and text geometry, S2 verifies against it, S10 draws it on the Gate A screen and S7 uses it on
contact sheets. Four sections inventing four box conventions (xywh vs corners, absolute vs
fractional, stored vs displayed coordinates) is exactly the divergence `docs/08 §1` exists to
prevent — and the coordinate-space half of it is a *correctness* problem, not a style one: a
face box in stored-pixel coordinates on an `Orientation=6` photo is rotated 90 degrees from
what a viewer sees, and using it unmapped puts the crop around empty sky.

## 3. Proposed minimal, additive change

Promote these from `pfs_ingest.models` into `pfs_contracts.domain.assets` unchanged; S2's
definitions were written against `docs/03` for exactly this move:

- `Box` — integer pixel rect with `contains(other, pad=)`, `intersection_area`, `translated`,
  `scaled`
- `FeatureKind` (`FACE`, `TEXT`) and `AnchorFeature` (kind, label, box|None, required, weight,
  `dropped_by_crop`)
- `NormalizedAsset`, `AnchorFormat` (+ the `ANCHOR_16X9` 2560x1440 constant), `Anchor`,
  `CropPlan`, `AnchorVerification`
- `Problem` (code, `Severity`, message) — generic; S7 and S11 both need something like it

Two conventions worth freezing with them, because they are the parts that go wrong silently:

1. **Boxes are always in displayed (post-orientation) coordinates.** Anything else is mapped
   at the boundary that produces it.
2. **A feature with no box is not "satisfied".** It is unverifiable, and reported.

## 4. Second, smaller finding: `VisionProvider.analyze` is Path-only

```python
def analyze(self, image: Path, schema: dict[str, Any]) -> dict[str, Any]: ...
```

Ingest holds bytes and a decoded image, never a path — originals live in object storage under
a content-addressed key. `pfs_ingest.features.VisionFeatureSource` therefore writes a scratch
PNG purely to satisfy the signature. Suggested additive fix: an optional `analyze_bytes(data:
bytes, schema)` on the protocol with a default that shells out to `analyze` via a temp file, so
no implementation breaks.

## 5. Local adapter in place meanwhile

Everything above lives in `src/pfs_ingest/models.py` and is re-exported from `pfs_ingest`.
S2 is complete and tested against it; adopting the contract version later is an import change.

## 6. Note on `docs/10-ACCEPTANCE-CRITERIA.md`

`CLAUDE.md` requires acceptance criteria to be updated in the same change as any design
decision, and `docs/10` currently has no ingest-facing criteria (AC-M1-01..04 start at
curation). S2's ownership rules forbid editing it, so the criteria this section actually holds
itself to are recorded here for whoever owns that file:

| Proposed | Criterion | Evidence |
|---|---|---|
| AC-M1-00a | Mixed-orientation input yields 16:9 2560x1440 anchors, upright, with no EXIF orientation tag on the artifact | `tests/ingest/test_pipeline.py`, `test_real_fixtures.py` (real `image48.jpeg`) |
| AC-M1-00b | An anchor is verified on the file read back from storage, by content and not only by shape | `test_anchors.py::test_verification_rejects_content_that_is_not_the_rendered_crop` |
| AC-M1-00c | Near-duplicates collapse across resize + brightness + re-encode; unrelated photos from the same shoot do not | `test_dedupe.py` (7 real transitions kept apart, 5 re-takes collapsed) |
| AC-M1-00d | A crop that slices a face or clips on-image text is rejected; a face dropped *whole* is reported, not blocked (the `image47` trade-off shipped) | `test_pipeline.py`, `test_anchors.py` |
