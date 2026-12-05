-- S9 · API, Auth, Entitlements & Credits — tables owned by this section.
--
-- Additive and forward-only, one file per change, named with the owning section (docs/08 §2).
-- No Postgres exists in this build, so this file is written and reviewed but NOT executed; the
-- in-memory repositories in src/pfs_api/memory.py and src/pfs_api/billing/repository.py implement
-- the same shapes and the same tenant predicate.
--
-- Shapes for credit_ledger and credit_reservation are taken from docs/03 §1 verbatim, with two
-- additions marked below.

CREATE TABLE tenant (
  id          text PRIMARY KEY,
  name        text NOT NULL,
  created_at  timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE app_user (
  id         text PRIMARY KEY,
  tenant_id  text NOT NULL REFERENCES tenant(id),
  email      text NOT NULL,
  role       text NOT NULL CHECK (role IN ('owner', 'member', 'support')),
  created_at timestamptz NOT NULL DEFAULT now(),
  UNIQUE (tenant_id, email)
);

-- Opaque bearer tokens, stored hashed. Revocation matters more than statelessness here: a leaked
-- long-lived token that cannot be revoked is the failure mode that actually hurts.
CREATE TABLE api_token (
  token_sha256 text PRIMARY KEY,
  user_id      text NOT NULL REFERENCES app_user(id),
  tenant_id    text NOT NULL REFERENCES tenant(id),
  revoked      boolean NOT NULL DEFAULT false,
  created_at   timestamptz NOT NULL DEFAULT now(),
  last_used_at timestamptz
);

CREATE TABLE project (
  id              text PRIMARY KEY,
  tenant_id       text NOT NULL REFERENCES tenant(id),
  name            text NOT NULL,
  policy_pack_id  text NOT NULL DEFAULT 'default',
  target_runtime_s integer NOT NULL DEFAULT 165,
  status          text NOT NULL CHECK (status IN (
                    'created', 'ingesting', 'awaiting_gate_a', 'planning',
                    'awaiting_gate_b', 'generating', 'complete', 'failed')),
  created_by      text NOT NULL REFERENCES app_user(id),
  created_at      timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX project_tenant_idx ON project (tenant_id, id);

-- The rights attestation is blocking (openapi.yaml POST /projects) and is the legal basis for
-- processing photographs of identifiable people (docs/05). Stored with the actor and the moment:
-- an attestation nobody can attribute is not an attestation.
CREATE TABLE consent_record (
  id              text PRIMARY KEY,
  tenant_id       text NOT NULL REFERENCES tenant(id),
  project_id      text NOT NULL REFERENCES project(id),
  attested_by     text NOT NULL REFERENCES app_user(id),
  attested_at     timestamptz NOT NULL,
  rights_attested boolean NOT NULL
);

-- One row per approval OR rejection of a gate. Gate A is mandatory (CLAUDE.md rule 8) and a gate
-- may sit for days (docs/03 §3), so nothing here expires.
CREATE TABLE gate_approval (
  id                     text PRIMARY KEY,
  tenant_id              text NOT NULL REFERENCES tenant(id),
  project_id             text NOT NULL REFERENCES project(id),
  gate                   text NOT NULL CHECK (gate IN ('a', 'b')),
  approved               boolean NOT NULL,
  actor                  text NOT NULL REFERENCES app_user(id),
  at                     timestamptz NOT NULL,
  include_asset_ids      text[] NOT NULL DEFAULT '{}',
  exclude_asset_ids      text[] NOT NULL DEFAULT '{}',
  overrides              jsonb NOT NULL DEFAULT '{}',
  -- Attempts are billed, so the cap is the user's protection and must be recorded as an explicit
  -- choice, never defaulted silently (docs/06 §5.2 ①).
  retry_budget_per_clip  integer CHECK (retry_budget_per_clip BETWEEN 1 AND 3),
  accept_ceiling_credits integer,
  reason                 text NOT NULL DEFAULT ''
);
CREATE INDEX gate_approval_project_idx ON gate_approval (tenant_id, project_id, gate, at DESC);

CREATE TABLE subscription (
  tenant_id     text PRIMARY KEY REFERENCES tenant(id),
  plan_id       text NOT NULL,
  status        text NOT NULL CHECK (status IN ('active', 'past_due', 'cancelled')),
  renews_at     timestamptz,
  last_topup_at timestamptz,
  cancelled_at  timestamptz,
  period_days   integer NOT NULL DEFAULT 30
);

-- Append-only. Never store a mutable balance: both balances are folds over this table, which is
-- the only way disputes and double-spends stay debuggable (docs/03 §1).
--
--   settled_balance   = Σ delta_credits WHERE kind IN
--                         (grant, subscription_topup, consume, refund, expiry, adjustment)
--   available_balance = settled_balance - Σ open reservations
--
-- Additions beyond docs/03 §1: `job_id` (per-job live spend without joining generations back to
-- jobs, which would put pipeline knowledge in the API) and `meta` (carries reservation_id on a
-- consume, and billable/failure_kind on a zero-credit row).
CREATE TABLE credit_ledger (
  id            text PRIMARY KEY,
  tenant_id     text NOT NULL REFERENCES tenant(id),
  ts            timestamptz NOT NULL,
  delta_credits integer NOT NULL,
  kind          text NOT NULL CHECK (kind IN (
                  'grant', 'subscription_topup', 'reserve', 'release',
                  'consume', 'refund', 'expiry', 'adjustment')),
  ref_type      text NOT NULL,
  ref_id        text NOT NULL,
  balance_after integer NOT NULL,   -- the AVAILABLE balance after this row; recomputable
  note          text NOT NULL DEFAULT '',
  job_id        text,
  meta          jsonb NOT NULL DEFAULT '{}'
);
CREATE INDEX credit_ledger_tenant_ts_idx ON credit_ledger (tenant_id, ts DESC, id DESC);
CREATE INDEX credit_ledger_job_idx ON credit_ledger (tenant_id, job_id) WHERE job_id IS NOT NULL;

-- Rows are immutable. Corrections are new `adjustment` rows, never updates (docs/03 §1 rule 5).
CREATE RULE credit_ledger_no_update AS ON UPDATE TO credit_ledger DO INSTEAD NOTHING;
CREATE RULE credit_ledger_no_delete AS ON DELETE TO credit_ledger DO INSTEAD NOTHING;

-- A segment's credits are reserved before its first clip is submitted, then consumed per
-- generation and the remainder released on segment completion. With chaining, running dry
-- mid-chain strands the rest of the film, so we reserve up front and pause rather than fail
-- dirty (docs/03 §1 rule 2, docs/06 §5.0).
CREATE TABLE credit_reservation (
  id               text PRIMARY KEY,
  tenant_id        text NOT NULL REFERENCES tenant(id),
  job_id           text NOT NULL,
  segment_id       text NOT NULL,
  credits_reserved integer NOT NULL CHECK (credits_reserved > 0),
  credits_consumed integer NOT NULL DEFAULT 0 CHECK (credits_consumed >= 0),
  estimate_basis   jsonb NOT NULL DEFAULT '{}',
  status           text NOT NULL CHECK (status IN ('open', 'consumed', 'released', 'expired')),
  -- Reservations must not leak on a crashed job (docs/03 §1 rule 3).
  expires_at       timestamptz NOT NULL,
  created_at       timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX credit_reservation_open_idx
  ON credit_reservation (tenant_id, status) WHERE status = 'open';
CREATE INDEX credit_reservation_expiry_idx
  ON credit_reservation (expires_at) WHERE status = 'open';
CREATE INDEX credit_reservation_job_idx ON credit_reservation (tenant_id, job_id);

-- The two folds, as views, so nothing has to restate the definition in SQL.
CREATE VIEW settled_balance_v AS
SELECT tenant_id, COALESCE(SUM(delta_credits), 0) AS settled
FROM credit_ledger
WHERE kind IN ('grant', 'subscription_topup', 'consume', 'refund', 'expiry', 'adjustment')
GROUP BY tenant_id;

CREATE VIEW available_balance_v AS
SELECT t.id AS tenant_id,
       COALESCE(s.settled, 0) AS settled,
       COALESCE(r.open_reservations, 0) AS open_reservations,
       COALESCE(s.settled, 0) - COALESCE(r.open_reservations, 0) AS available
FROM tenant t
LEFT JOIN settled_balance_v s ON s.tenant_id = t.id
LEFT JOIN (
  SELECT tenant_id,
         SUM(GREATEST(0, credits_reserved - credits_consumed)) AS open_reservations
  FROM credit_reservation
  WHERE status = 'open'
  GROUP BY tenant_id
) r ON r.tenant_id = t.id;
