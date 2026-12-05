# PFS — Photo-Film System · Design Overview

**Status:** M0 design complete · S1 contracts built and committed · Wave 1 not started.
Live status and decision log: `STATE.md`.
**Working name:** PFS (naming TBD — don't invest in branding yet).
**Origin:** derived from building `Dairyco-2026.mp4` by hand over 5 days.
See the reference project's prompt playbook (private, not in this repo) for the raw evidence
behind every design claim in these docs.

---

## 1. What it is

A user drops a folder of photos (upload or Google Drive), picks a song, and gets back a 2–3 minute
cinematic film in which the photos are *animated and physically connected* — not cross-faded like a
slideshow. Subscription + credits, à la Kling.

## 2. The thesis

> The generation API is 10% of this system. The other 90% is choosing what to show, designing a
> physical transition between each pair of photos, chaining frames so clips join invisibly, and
> **measuring** the result instead of trusting it.

Every failure in the reference project came from that 90%. A product that wraps a video API and
concatenates clips produces exactly the output the reference user rejected on day one:
*"the transistion is like powerpoint, a old transistion."*

## 3. The four things being productized

| # | Capability | Why it's hard | Doc |
|---|---|---|---|
| 1 | **Curation with taste and safety** | A celebration film must never include the Memorial Day or breast-cancer-awareness photos sitting in the same folder. No "best photo" ranker catches that. | `05` |
| 2 | **Transition design from photo pairs** | Requires the occluder rule, a device library, and enforced variety. Naive prompting cross-dissolves. | `02` |
| 3 | **Frame chaining** | Turns "clips that need per-join repair in an editor" into "drop it in and play". Measured: join error 12.5–17.7 → **2.6–3.7**. | `01` |
| 4 | **Numeric QC with auto-repair** | 12 of ~35 generations in the reference project were rejects. A human caught them all. The system must catch them itself. | `04` |

## 4. Locked decisions

| Decision | Value | Rationale |
|---|---|---|
| Backend | **Python** core | All proven code (QC math, ffmpeg/PIL/numpy, model adapters) is already Python. Porting the one part that demonstrably works would be the worst possible trade. |
| Frontend | **TypeScript** + React | The interesting screens are review UIs; TS is the right tool. |
| Split | Python pipeline/API, TS web app | Two deployables, clean HTTP boundary. |
| Milestone order | design → contracts → parallel sections | M0 and S1 are done; `docs/08` governs the rest. |
| GPUs | **None** | Video models are external APIs. Compute is I/O, orchestration, waiting, and ffmpeg. This keeps infra cost near-irrelevant (see `06`). |

## 5. Open decisions (live list in `STATE.md §3`)

| # | Decision | Recommendation | Where |
|---|---|---|---|
| 1 | Cloud provider | **Don't choose it for credits** — infra is ~0.2% of unit cost. Choose on org fit. | `06 §3` |
| 2 | Video model(s) at launch | MiniMax H3 (proven) + one credit-funded alternative behind the same adapter | `02 §2`, `06 §3` |
| 3 | Orchestration | Postgres state machine + Arq for M1; Temporal if concurrency demands it | `01 §4` |
| 4 | Whether films may ship fully unattended | **No** — keep a human gate on the curated set | `05 §2` |
| ~~5~~ | **Resolved:** the meter counts **every attempt**, full pass-through | if the vendor charges us, the user is charged. Caps + pre-disclosure at Gate B are the user's protection | `06 §5.2` |
| ~~6~~ | **Resolved: BOTH, built in parallel** (owner, 2026-08-20) | one product, two tiers. The corporate surface is already built; the consumer tier needs a **cheap film shape** because $35–40 is fatal there — see `09 §3` | `09 §3` |

**Two questions to answer before writing code**, because they can invalidate the business rather than
merely reshape it:
1. Does the video vendor's ToS permit generating video of real, identifiable people from user-supplied
   photos? (`09 §2`)
2. Does any alternative provider support **`last_frame`**? Without it, chaining is impossible and the
   quality thesis collapses. (`06 §3`)

## 6. Non-goals for v1

- No in-browser NLE. Deliver an MP4 **plus** an editor project export; don't compete with kdenlive.
- No custom model training or hosting.
- No stock/asset library.
- No automatic music licensing — user supplies the track and owns that risk.
- No fully unattended "photos in, published film out" flow (see `05`).

## 7. Document set

| Doc | Contents |
|---|---|
| `STATE.md` | **where we are right now** — status, decision log, open questions, how to resume |
| `00-OVERVIEW.md` | this file |
| `01-ARCHITECTURE.md` | pipeline, orchestration, chain graph, caching, review gates, latency |
| `02-INTERFACES.md` | model adapters, capability descriptors, TransitionSpec, prompt compilers, device library |
| `03-DATA-MODEL.md` | entities, schema, storage layout, state machines |
| `04-QC-ENGINE.md` | metrics, thresholds, repair ladder, severity model |
| `05-POLICY-AND-PRIVACY.md` | policy packs, platform invariants, consent, retention |
| `06-COST-AND-CLOUD.md` | measured unit economics, credit programs, provider choice, pricing |
| `07-OBSERVABILITY-AND-BI.md` | telemetry planes, dashboards, alerts, operator UI, the Prompt Ledger |
| `08-AGENT-BUILD-PLAN.md` | 12 sections for parallel agent teams, contracts, ownership map, acceptance |
| `09-ROADMAP.md` | milestones, risks, open decisions, known gaps |
| `10-ACCEPTANCE-CRITERIA.md` | **the single place acceptance is defined** — stable IDs, measurable conditions, per tier. Update it in the same change as any design decision |

**Read `02` first.** It's the contract twelve parallel teams inherit, and the one artifact where a mistake
multiplies.
