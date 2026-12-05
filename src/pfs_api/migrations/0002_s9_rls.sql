-- S9 · Row-level security on tenant_id (docs/03 §4).
--
-- Executed for the first time on 2026-08-20 against PostgreSQL 16.15. It applied without a syntax
-- error and enforced almost nothing: the two balance views ignored every policy below, `tenant` had
-- neither a policy nor a grant, the role it creates could not log in, and with the policies active
-- no request could authenticate. Every one of those is repaired in 0004, which names the
-- observation that found it. Read that file before trusting this one.
--
-- The application connects as a NON-superuser, non-owner role. RLS is silently skipped for table
-- owners and BYPASSRLS roles, which is the classic way a policy suite looks correct and enforces
-- nothing.
--
-- Platform invariants (fabricated face, fabricated speech) are NOT tenant-scoped and are not
-- reachable from any policy here: no tenant, plan or config path can grant an exemption
-- (docs/03 §4, docs/05 §1, CLAUDE.md rule 3).

-- A role is CLUSTER-scoped while a migration ledger is DATABASE-scoped, so a bare `CREATE ROLE`
-- fails with `DuplicateObject: role "pfs_app" already exists` the first time these migrations are
-- pointed at a second database in the same cluster — which is exactly what the test harness does,
-- and what a staging database beside production would do. Guarded rather than left to the runner:
-- a runner that special-cases a known-bad statement is worse than a statement that is correct.
--
-- LOGIN is granted in 0004. Created NOLOGIN here so a half-applied schema never has a reachable
-- role with table grants and no policies.
DO $$
BEGIN
  IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'pfs_app') THEN
    CREATE ROLE pfs_app NOLOGIN;
  END IF;
END
$$;

-- The scope. Set per request/transaction, from the authenticated principal, never from user input:
--   SET LOCAL pfs.tenant_id = '<tenant id from the bearer token>';
CREATE OR REPLACE FUNCTION pfs_current_tenant() RETURNS text
LANGUAGE sql STABLE AS $$
  SELECT nullif(current_setting('pfs.tenant_id', true), '')
$$;

ALTER TABLE app_user           ENABLE ROW LEVEL SECURITY;
ALTER TABLE api_token          ENABLE ROW LEVEL SECURITY;
ALTER TABLE project            ENABLE ROW LEVEL SECURITY;
ALTER TABLE consent_record     ENABLE ROW LEVEL SECURITY;
ALTER TABLE gate_approval      ENABLE ROW LEVEL SECURITY;
ALTER TABLE subscription       ENABLE ROW LEVEL SECURITY;
ALTER TABLE credit_ledger      ENABLE ROW LEVEL SECURITY;
ALTER TABLE credit_reservation ENABLE ROW LEVEL SECURITY;

-- FORCE so the owner is subject to the policies too. Without it, a migration or a psql session as
-- the owner reads every tenant's ledger.
ALTER TABLE app_user           FORCE ROW LEVEL SECURITY;
ALTER TABLE api_token          FORCE ROW LEVEL SECURITY;
ALTER TABLE project            FORCE ROW LEVEL SECURITY;
ALTER TABLE consent_record     FORCE ROW LEVEL SECURITY;
ALTER TABLE gate_approval      FORCE ROW LEVEL SECURITY;
ALTER TABLE subscription       FORCE ROW LEVEL SECURITY;
ALTER TABLE credit_ledger      FORCE ROW LEVEL SECURITY;
ALTER TABLE credit_reservation FORCE ROW LEVEL SECURITY;

CREATE POLICY app_user_tenant ON app_user
  USING (tenant_id = pfs_current_tenant())
  WITH CHECK (tenant_id = pfs_current_tenant());

CREATE POLICY api_token_tenant ON api_token
  USING (tenant_id = pfs_current_tenant())
  WITH CHECK (tenant_id = pfs_current_tenant());

CREATE POLICY project_tenant ON project
  USING (tenant_id = pfs_current_tenant())
  WITH CHECK (tenant_id = pfs_current_tenant());

CREATE POLICY consent_record_tenant ON consent_record
  USING (tenant_id = pfs_current_tenant())
  WITH CHECK (tenant_id = pfs_current_tenant());

CREATE POLICY gate_approval_tenant ON gate_approval
  USING (tenant_id = pfs_current_tenant())
  WITH CHECK (tenant_id = pfs_current_tenant());

CREATE POLICY subscription_tenant ON subscription
  USING (tenant_id = pfs_current_tenant())
  WITH CHECK (tenant_id = pfs_current_tenant());

-- The ledger is append-only for everyone: SELECT and INSERT policies only, and the no-update /
-- no-delete rules from 0001 stay in force.
CREATE POLICY credit_ledger_read ON credit_ledger FOR SELECT
  USING (tenant_id = pfs_current_tenant());
CREATE POLICY credit_ledger_append ON credit_ledger FOR INSERT
  WITH CHECK (tenant_id = pfs_current_tenant());

CREATE POLICY credit_reservation_tenant ON credit_reservation
  USING (tenant_id = pfs_current_tenant())
  WITH CHECK (tenant_id = pfs_current_tenant());

GRANT SELECT, INSERT, UPDATE ON app_user, api_token, project, gate_approval, subscription,
  credit_reservation TO pfs_app;
GRANT SELECT, INSERT ON consent_record, credit_ledger TO pfs_app;
GRANT SELECT ON settled_balance_v, available_balance_v TO pfs_app;

-- Authorisation reads `available`, and the read-then-insert must be one critical section or two
-- concurrent jobs both pass the check and oversell (docs/03 §1). In Postgres that is:
--
--   BEGIN;
--     SELECT available FROM available_balance_v WHERE tenant_id = pfs_current_tenant() FOR UPDATE;
--     -- ^ needs a lockable anchor row; lock subscription (one row per tenant) rather than the view
--     INSERT INTO credit_reservation (...);
--     INSERT INTO credit_ledger (kind, ...) VALUES ('reserve', ...);
--   COMMIT;
--
-- CreditService holds exactly one lock across the same read-then-insert, which is what the
-- parallel-request test in tests/api/test_concurrency.py proves.
