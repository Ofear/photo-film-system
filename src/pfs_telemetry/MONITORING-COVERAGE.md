# S12 — monitoring coverage against the stated requirement

> Requirement, verbatim: *"monitor everything, usage, errors, users, servers, stability, credits, subscribers, prompts, workflows, bi"*

**Generated from `pfs_telemetry/coverage.py`. Do not edit by hand** — every dashboard, alert, metric and ledger column named below is checked to exist by `validate_coverage()`, and `tests/telemetry/test_coverage.py` fails if this file and the code disagree.

- covered: 5/10 — usage, errors, stability, prompts, workflows
- partial: 4/10 — users, servers, credits, bi
- not covered: 1/10 — subscribers

| Requirement | Status | Covered by | Gap |
|---|---|---|---|
| **usage** | covered | dashboards: `service-health`, `product-funnel`; modules: `metrics`, `middleware`, `ledger` | — |
| **errors** | covered | dashboards: `service-health`; alerts: `provider_error_spike`; modules: `spans`, `logs`, `middleware` | — |
| **users** | partial | dashboards: `product-funnel`; alerts: `stuck_gates`; modules: `metrics`, `ledger` | No per-user identity anywhere in the telemetry or ledger planes, by design: the ledger holds only salted tenant/project hashes because it is retained indefinitely. True MAU/WAU and per-user cohorts must be computed in the operational database, where `user` and `session` live. |
| **servers** | partial | dashboards: `service-health`; alerts: `encode_backlog`, `queue_starvation`; modules: `metrics`, `propagation` | Host-level CPU, memory, disk and network are not emitted by application code and should not be: they come from the platform's own collector (node exporter, cloud monitoring agent, or the container runtime). The panels reference them; nothing in this repo produces them, so the dashboard is incomplete until a collector is deployed. |
| **stability** | covered | dashboards: `service-health`, `pipeline-quality`; alerts: `generation_stall_rate`, `queue_starvation`, `qc_first_pass_collapse`; modules: `alerts`, `ledger`, `propagation` | — |
| **credits** | partial | dashboards: `cost-and-credits`; alerts: `balance_floor`; modules: `metrics`, `alerts`, `ledger` | Only the *consume* side is instrumented here. Grants, subscription top-ups, reservations, releases, expiries and adjustments live in `credit_ledger` (`docs/03 §1`) and need an emitter on that table before granted/consumed/expired can be shown together. Open reservations — the number that determines whether a tenant can start a film — are not observable from this package at all. |
| **subscribers** | not covered | — | No subscription or revenue events exist to instrument. The ledger deliberately cannot answer this: it is de-identified and holds no plan, price or subscription state. Margin per tier needs retail price joined to ledger COGS, and the retail side is not in this plane. Defined as a `docs/07 §3.3` requirement; deliverable at M2 with the warehouse ELT, not before. |
| **prompts** | covered | dashboards: `prompt-ledger`; modules: `ledger`, `deidentify` | — |
| **workflows** | covered | dashboards: `service-health`; alerts: `queue_starvation`; modules: `propagation`, `spans`, `operator`, `middleware` | — |
| **bi** | partial | dashboards: `prompt-ledger`, `cost-and-credits`, `pipeline-quality`; modules: `ledger`, `dashboards` | Every BI query defined here reads `ledger_generation` directly. There is no ELT, no star schema and no warehouse — `docs/07 §7` puts those at M2/M3 on purpose ("don't build a data platform before there's a product"). Product-side and revenue-side questions therefore cannot be answered yet; the cost, quality and prompt questions can. |

## Detail

### usage — covered

Request and generation volume per tenant, films delivered, funnel step counts, generated seconds by model and resolution.

Metrics: `pfs.requests`, `pfs.generations`, `pfs.films.delivered`, `pfs.funnel.steps`

Ledger columns: `duration_s`, `resolution`, `model_id`, `attempt`

### errors — covered

Error rate by class (4xx / 5xx / provider), `failure_kind` on every failed span and every non-billable ledger row, and the full untruncated provider error body in logs.

Metrics: `pfs.stage.errors`, `pfs.provider.errors`

Ledger columns: `failure_kind`, `billable`

### users — partial

Funnel drop-off per stage, per-tenant activity, stuck human gates, and the regeneration rate that shows where users disagree with QC.

Metrics: `pfs.funnel.steps`, `pfs.job.awaiting_input_age_days`

Ledger columns: `tenant_hash`, `project_hash`, `user_regenerated`

**Gap:** No per-user identity anywhere in the telemetry or ledger planes, by design: the ledger holds only salted tenant/project hashes because it is retained indefinitely. True MAU/WAU and per-user cohorts must be computed in the operational database, where `user` and `session` live.

**Owner:** S9 (api) — users/sessions; ELT to the warehouse is M2

### servers — partial

Worker count, queue depth, oldest-unacked age, DB pool saturation and the per-stage latency that saturation shows up in first.

Metrics: `pfs.workers.count`, `pfs.queue.depth`, `pfs.queue.oldest_ready_age_s`, `pfs.db.pool_in_use`

**Gap:** Host-level CPU, memory, disk and network are not emitted by application code and should not be: they come from the platform's own collector (node exporter, cloud monitoring agent, or the container runtime). The panels reference them; nothing in this repo produces them, so the dashboard is incomplete until a collector is deployed.

**Owner:** deployment / infra — not a section in `docs/08 §2`

### stability — covered

Stall rate, queue starvation, retry factor, first-attempt pass rate and its week-over-week collapse, plus trace-fragmentation as a meta-check that the monitoring itself is intact.

Metrics: `pfs.provider.stalls`, `pfs.qc.first_attempt_pass`, `pfs.trace.context_missing`

Ledger columns: `attempt`, `qc_verdict`, `accepted`

### credits — partial

Credits consumed per generation, provider balance measured in days of forecast spend, cost per finished second and per film, and the non-billable share by failure kind.

Metrics: `pfs.credits.consumed`, `pfs.provider.balance_usd`

Ledger columns: `cost_usd`, `credits_consumed`, `billable`

**Gap:** Only the *consume* side is instrumented here. Grants, subscription top-ups, reservations, releases, expiries and adjustments live in `credit_ledger` (`docs/03 §1`) and need an emitter on that table before granted/consumed/expired can be shown together. Open reservations — the number that determines whether a tenant can start a film — are not observable from this package at all.

**Owner:** S9 (api) — owns credit_ledger and credit_reservation

### subscribers — not covered

Subscription MRR, ARPU, churn and reactivation, plan-tier distribution, credit-pack attach rate, films per subscriber per month, gross margin per plan tier.

**Gap:** No subscription or revenue events exist to instrument. The ledger deliberately cannot answer this: it is de-identified and holds no plan, price or subscription state. Margin per tier needs retail price joined to ledger COGS, and the retail side is not in this plane. Defined as a `docs/07 §3.3` requirement; deliverable at M2 with the warehouse ELT, not before.

**Owner:** S9 (api) — subscriptions/billing; warehouse star schema is M3

### prompts — covered

One de-identified `ledger_generation` row per generation with the prompt text, its hash, the creative shape that produced it, every QC measurement and the outcome — the compounding asset. Plus drift detection on identical prompt hashes, per-clause correlation against failure modes, and a hash join from each row back to the exact `ModelPayload` that produced it. Two scrubbing layers: an exact allow-list, and an undeclared-name heuristic that refuses the write.

Metrics: `pfs.ledger.rows`, `pfs.ledger.duplicates_suppressed`

Ledger columns: `prompt_text`, `prompt_hash`, `prompt_token_count`, `repair_rule_applied`, `payload_prompt_sha256`, `payload_body_sha256`

### workflows — covered

One trace per job across every stage including queue hops, plus the operator step DAG with per-step status, attempt, input hash, duration and error, per-clip drill-down, audited actions and a replay plan.

Metrics: `pfs.stage.duration_s`, `pfs.trace.context_missing`

### bi — partial

The operational and strategic questions in `docs/07 §6`: real cost per film and per second, retry factor week over week, which device family costs most in retries, pass rate by model and device family, and whether first-attempt pass rate is improving as the ledger grows.

Ledger columns: `model_id`, `device_family`, `cost_usd`, `accepted`, `qc_verdict`

**Gap:** Every BI query defined here reads `ledger_generation` directly. There is no ELT, no star schema and no warehouse — `docs/07 §7` puts those at M2/M3 on purpose ("don't build a data platform before there's a product"). Product-side and revenue-side questions therefore cannot be answered yet; the cost, quality and prompt questions can.

**Owner:** M2 ELT / M3 star schema — sequencing decision, not a missing section
