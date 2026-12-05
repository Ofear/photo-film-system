# CCR — QC needs a report type, a reason code, and a frame-inspector protocol

**Filed by:** S7 (QC Engine)
**Against:** `src/pfs_contracts/`
**Status:** **RESOLVED** by S1 — `QCMetric` gained `reason`, `detail` and `suppressed`; `QCReport` added with `worst_severity`/`is_shippable`/`reasons` (all excluding suppressed metrics); `FrameInspector` protocol added with `FrameSample`/`FrameFinding`. Retire the equivalents in `src/pfs_qc/types.py` and `inspector.py`, and keep your conformance suite — it caught the empty-sample bug.
**Kind:** additive

Per `docs/08 §1`, S7 has not edited `pfs_contracts/`. Three gaps were found while building the
engine. Each has a local equivalent in `src/pfs_qc/types.py` that S7 uses in the meantime.

---

## 1. There is no `QCReport` in the contracts

`pfs_contracts.domain` supplies `QCMetric`, `QCVerdict` and `Severity`, but nothing that
carries *one clip's whole result*. S6 (orchestration) has to consume a QC result to decide
whether to advance, repair or escalate a step, and S9/S10 need it for the regenerate dialog
and the escalation screen.

**Local adapter:** `pfs_qc.types.QCReport` — clip id, verdict, findings, repair requests,
contact-sheet path, frame findings, plus derived `is_shippable` / `worst_severity` /
`reasons`. `QCReport.metrics()` narrows to a tuple of contract `QCMetric` so a consumer that
only knows the contract type still works today.

**Requested change:** promote a `QCReport` shape into `contracts/domain`, additively.

---

## 2. `QCMetric` cannot say *why* a metric failed

`QCMetric` is `name / value / threshold / passed / severity`, and it is `frozen` with
`extra="forbid"`. There is no field for a reason.

This matters more than it looks. **AC-G-01 grades the reason, not the rejection:** "rejecting
for the wrong reason means the metric is coincidentally right and will misfire on new
material." The repair ladder is also keyed on the reason, not the metric — metric 6 failing
because a prop never rendered (`coverage_peak_too_dark` on a `NATIVE_TO_SCENE` entry) takes a
different first rung than metric 6 failing because a vapour build never happened.

A concrete case from the corpus: clip_16b must fail on `dead_hold_too_long` and **not** on
`frozen_samples`. Both are the same metric family and the same severity; only the reason
distinguishes a correct verdict from a coincidental one. With `QCMetric` alone that
distinction cannot be transmitted across the boundary.

**Local adapter:** `pfs_qc.types.QCFinding` adds `reason: Reason`, a `detail: dict[str, float]`
of measured numbers for the escalation path, and a `suppressed` flag recording that a context
override switched the metric off. `Reason` is a `StrEnum` of 20 codes.

**Requested change:** add an optional `reason: str = ""` and `detail: dict[str, float]` to
`QCMetric` (additive, no version bump), or accept `QCFinding` alongside it.

Note the `suppressed` flag is not cosmetic either: an end card *passing* metric 3 and metric 3
*not applying* to an end card are different facts, and an operator debugging a verdict needs
to tell them apart.

---

## 3. There is no protocol for the model-backed metrics (9 and 10)

Metrics 1–8 and 11 are arithmetic. Metric 9 (output safety) and metric 10 (text integrity)
need a model — recognising a cheeseburger, a headless person, or garbled Hebrew is not a
numpy operation.

`VisionProvider` exists but is shaped for per-*photo* analysis: `analyze(image: Path, schema)`.
QC needs to hand over *many decoded frames in memory* from one clip and get back a list of
per-frame findings; writing 40 PNGs to disk per generation to fit the existing signature would
be wasteful and would lose the frame indices that make a defect locatable.

**Local adapter:** `pfs_qc.inspector.FrameInspector`, with `inspect()` and `read_text()` over
`FrameSample(index, timestamp_s, frame)`. It ships with two fakes (`CleanFrameInspector`,
`RecordedFrameInspector`) and a conformance suite (`tests/qc/test_inspector.py::
check_frame_inspector`) written to run unchanged against a live vision adapter, per
`docs/08 §1` rule 3.

The conformance suite immediately earned its place: it caught the `RecordedFrameInspector`
returning recorded findings for an *empty* sample list, which would have let metric 9 and 10
report clean on a clip nobody looked at.

**Requested change:** promote `FrameInspector` into `contracts/protocols`, or extend
`VisionProvider` with a frame-sequence method.

---

## 4. Two recorded figures that do not reproduce (no change requested)

Recorded here for the ledger, not as contract requests. Neither affects a verdict.

| Recorded | Measured at the analysis basis | Note |
|---|---|---|
| clip_23b emblem locked **3.1s** at (450.0, 163.3) | **1.33s** at (120.3, 81.9), centroid std 0.018px | The *phenomenon* reproduces decisively — the lock is numerically exact. The span and the coordinate space do not. The recorded centroid is presumably from a different resolution and a colour-keyed emblem region rather than a luma threshold. `test_clip_23b_emblem_is_pixel_stationary` asserts the phenomenon, not the figure. |
| 06→07 brightness drift **−6.2** | **−1.87** | The join classification is unaffected (both fail metric 1 decisively: measured 9.15 against a 4.0 threshold). Likely measured against the source anchor rather than the extracted last frame. |
| clip_22c coverage peak **201** | **197.5** | Below the naive `> 200` gate either way, so the canary holds — and holds *harder* at the measured value. |
