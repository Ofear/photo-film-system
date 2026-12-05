# PFS — Photo-Film System

Turns a folder of photos + a song into a cinematic 2-3 minute film in which the photos are
animated and physically connected — not cross-faded like a slideshow.

**Status: working prototype, not a product.** All 13 sections are built and wired: ingest,
analysis, planning, model adapters, orchestrator, QC, assembly, HTTP API (Postgres with
tenant isolation), web app with a storyboard editor, policy, telemetry and the pipeline driver.
A whole film runs through the orchestrator. Real chained clips and a six-scene film from a
written script were generated against the live MiniMax H3 API and assembled.

Known gaps: QC passes some takes that a human rejects (proposed metrics 12-16 are not built
yet), there is no deployment, and some contract change requests are still open.
See `docs/STATE.md` for the current state and `docs/HANDOFF.md` for the detail.

## Why this exists

Derived from building `Dairyco-2026.mp4` by hand (23 clips, 2:46.5, MiniMax H3 at 2K) over five
days. Everything in `docs/` is evidence-backed by that project rather than speculative.

> The generation API is 10% of this system. The other 90% is choosing what to show, designing
> a physical transition between each pair of photos, chaining frames so clips join invisibly,
> and **measuring** the result instead of trusting it.

## Layout

```
docs/                     design set — read 00-OVERVIEW.md, then 02-INTERFACES.md
  STATE.md, HANDOFF.md    where the project stands and what is next
  ccr/                    contract change requests and their verdicts
src/pfs_contracts/        S1: the shared vocabulary (types, validation rules, protocols, fakes)
src/pfs_ingest/           S2: photo intake, normalize, dedupe, anchors
src/pfs_analysis/         S3: curation, ranking, selection
src/pfs_planning/         S4: the storyboard and transition plan
src/pfs_models/           S5: video and language model adapters (MiniMax H3)
src/pfs_orchestrator/     S6: the job graph and its state machine
src/pfs_qc/               S7: numeric QC of generated clips
src/pfs_assembly/         S8: cutting, joining and delivering the film
src/pfs_api/              S9: the HTTP API (FastAPI, in-memory or Postgres)
web/                      S10: the web app, zero npm dependencies
src/pfs_policy/           S11: policy packs (advice, not refusal)
src/pfs_telemetry/        S12: telemetry and the cost ledger
src/pfs_pipeline/         S13: the composition root and the production driver
openapi.yaml              the HTTP contract
tests/                    pytest suites per section
```

## Quickstart

```bash
uv venv && uv pip install -e ".[dev,sections]"
.venv/bin/python -m pytest tests -m "not fixtures"   # fast suite, about 2-3 minutes
.venv/bin/python -m ruff check .
cd web && npm test                                    # web app, node 22 built-in runner
```

No API key is needed for the tests. Real generation needs a MiniMax API key; every section can
also run against the offline fakes in `pfs_contracts.fakes`.

Database tests skip unless `PFS_DATABASE_URL` points at a Postgres server
(`uv pip install -e ".[postgres]"`). The corpus tests (`-m fixtures`) need the private
reference clips in `corpus/` (or `PFS_FIXTURES`) and skip without them.

## The two things most likely to be got wrong

1. **The two-phase validation split.** V1-V9 are checkable at Gate B before any spend. V10-V11
   need the *resolved* first frame, which for every clip after the first does not exist until
   the previous clip has been generated. Gate B cannot promise them; they run pre-`submit()`
   and V10 auto-repairs rather than blocking a running film.
2. **Chaining.** Clip N+1's `first_frame` must be clip N's real extracted last frame, not the
   source photo. Measured on the reference film: the model honours `first_frame` to ~3.5 but
   lands on `last_frame` only to ~12.3, so photo-to-photo generation leaves a ~12-point join
   that a human then fixes by hand. Chaining makes it 2.6-3.7.

## Contributing (parallel agent teams)

See `docs/08-AGENT-BUILD-PLAN.md`. Three rules: contracts are frozen before sections start;
one section = one directory with no cross-writes; every section ships a fake and contract
tests. Need a contract change? File a Contract Change Request in `docs/ccr/` — do not edit `src/pfs_contracts/`.
