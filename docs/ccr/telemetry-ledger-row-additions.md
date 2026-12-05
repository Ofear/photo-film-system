# CCR — `ledger_generation` needs six columns the design doesn't list

**Filed by:** S12 (telemetry)
**Affects:** `docs/07 §5` (the row definition), S6 (writes the row), S7 (supplies QC fields), S9 (COGS/BI reads)
**Status:** **RESOLVED** by S1 — all six columns added to `docs/07 §5` (`generation_id` as PRIMARY KEY, `billable`, `credits_consumed`, `failure_kind`, `payload_prompt_sha256`, `payload_body_sha256`), with the reasoning for keeping hashes rather than the prompt recorded inline.

## What's wrong

`docs/07 §5` lists the `ledger_generation` columns, and `docs/10` requires **AC-M1-09: exactly
one `ledger_generation` row per generation, billable or not**. As written, the row cannot
satisfy that criterion and cannot answer the question the criterion exists for.

1. **No key.** There is no `generation_id`. "Exactly one row per generation" is not enforceable
   without one — the uniqueness has to live in a `UNIQUE`/`PRIMARY KEY` constraint, or a retried
   worker writes a second row and every rate computed from the table is quietly wrong. Dedupe by
   `(prompt_hash, attempt, ts)` is not a substitute: `ts` differs between the two writes.

2. **A zero-cost row is ambiguous.** `docs/03 §1` billing rule 4 says outcomes the vendor did
   not charge for still write a row so attempt counts, pass rates and COGS stay measurable. But
   with only `cost_usd`, `cost_usd = 0` cannot be distinguished from a free success, and there is
   nothing recording *why* nothing was charged. Both `billable` and `failure_kind` are needed;
   `failure_kind` already exists as an enum in `pfs_contracts.domain.enums.FailureKind` and as a
   column on `generation` (`docs/03 §1`), so this is a copy, not a new concept.

3. **Credits are not derivable from dollars.** `credits_consumed` is a function of the credit
   multiplier per model and resolution (`docs/06 §5.1`), which is exactly the thing routing
   changes without changing the user's price. Recomputing it from `cost_usd` at query time in the
   warehouse would reconstruct a pricing decision from a COGS number and get margin per tier
   wrong in both directions.

4. **No join back to the request.** `ModelPayload` (added to `pfs_contracts.domain.values` after
   S5's CCR) carries `prompt_sha256` and `body_sha256`, and the ledger has nowhere to put them.
   Without them "show me every outcome produced by these exact words" — the question behind
   `docs/07 §5.3` and `§5.4` — has to be answered by string-matching a de-identified prompt
   against a transactional one that still has the names in it. That join does not work, and
   trying to make it work is how someone ends up copying `compiled_prompt` into the warehouse.

## Minimal change

Add six columns to `docs/07 §5`, all additive:

| Column | Type | Why |
|---|---|---|
| `generation_id` | uuid, primary key | enforces AC-M1-09 |
| `billable` | boolean | separates "not charged" from "cost zero" |
| `credits_consumed` | numeric | retail side of the margin calculation |
| `failure_kind` | text (`FailureKind`) | why an attempt produced no video |
| `payload_prompt_sha256` | text | join to `transition_spec.compiled_prompt` |
| `payload_body_sha256` | text | join to the exact request body sent |

`generation_id` is an internal identifier and not personal data, so it does not weaken the
de-identification stance in `docs/07 §5` — it identifies an attempt, not a person, and the
tenant/project columns stay hashed.

The two hashes deserve their own note, since they are hashes *of* personal data. They are
one-way, unreadable, and useless without the transactional row they point at — so they enable
the join for someone who already holds `transition_spec` and reveal nothing to someone who
doesn't. `prompt_hash` stays as it is, over the **de-identified** text, because drift detection
compares a stored prompt against itself over time and must hash the column it sits beside.

## Meanwhile

`src/pfs_telemetry/ledger.py` already carries all six, and `LEDGER_DDL` in that module is the
statement whoever owns `migrations/` should copy. No section is blocked. If the change is
declined, `LedgerWriter` still works but AC-M1-09 becomes untestable against the real table, the
non-billable share panel in the `cost-and-credits` dashboard has no source column, and the
`prompt-ledger` dashboard's clause-correlation and drift panels lose their join.

`GenerationOutcome` takes `ModelPayload` whole rather than copying fields out of it, so the row
and the request it describes agree by construction. `failure_kind` is validated against
`pfs_contracts.domain.enums.FailureKind` at the writer — a BI dimension with three spellings
across three sections cannot be grouped.
