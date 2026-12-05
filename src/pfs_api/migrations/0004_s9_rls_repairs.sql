-- S9 · repairs to 0001/0002, found by running them for the first time (2026-08-20).
--
-- 0001-0003 were written and reviewed but never executed. They apply without a syntax error, and
-- that is exactly what made them dangerous: every defect below is a *semantic* one that only a
-- live server reports, and one of them is a cross-tenant read.
--
-- Each fix names the observation that produced it. Nothing here alters another section's table.

-- ---------------------------------------------------------------------------
-- DEFECT 1 (cross-tenant leak) — the two balance views ignore row-level security.
--
-- Observed as pfs_app with `SET pfs.tenant_id = 't_acme'`:
--   SELECT * FROM settled_balance_v  ->  ('t_acme', 1000), ('t_rival', 7)
-- and with no scope set at all, the same two rows. So any authenticated tenant could read every
-- other tenant's settled and available balance, and 0002 GRANTed exactly that.
--
-- Cause: since PostgreSQL 15 a view defaults to `security_invoker = false`, so the view body runs
-- as the view's OWNER. The owner here is the migration role, which is superuser and BYPASSRLS, so
-- the policies on credit_ledger and credit_reservation were never consulted. Enabling RLS on a
-- table does nothing for a view over it.
--
-- A policy suite that looks correct and enforces nothing is the failure 0002's own header warned
-- about; it warned about the wrong object.
ALTER VIEW settled_balance_v   SET (security_invoker = true);
ALTER VIEW available_balance_v SET (security_invoker = true);

-- ---------------------------------------------------------------------------
-- DEFECT 2 — `tenant` was the one table left without RLS, and without any grant.
--
-- 0002 enables RLS on eight tables and skips `tenant`. The omission was masked, not survived: the
-- GRANT list also skips `tenant`, so `SELECT ... FROM tenant` as pfs_app raised
-- `InsufficientPrivilege: permission denied for table tenant` — i.e. TenantRepo could not have
-- worked at all. Granting it without a policy would have turned that error into a list of every
-- customer's name.
--
-- available_balance_v joins `tenant` to emit a row for a tenant with no ledger history, so this
-- policy is also what keeps DEFECT 1's fix from returning a bare row per foreign tenant.
ALTER TABLE tenant ENABLE ROW LEVEL SECURITY;
ALTER TABLE tenant FORCE ROW LEVEL SECURITY;

CREATE POLICY tenant_self ON tenant
  USING (id = pfs_current_tenant())
  WITH CHECK (id = pfs_current_tenant());

-- INSERT is scoped by the same predicate: a tenant row may only be created inside a transaction
-- that has already declared it. Onboarding therefore reads
--   SET LOCAL pfs.tenant_id = '<new id>'; INSERT INTO tenant ...
-- which is deliberate — it means no code path can create a tenant it is not acting as.
GRANT SELECT, INSERT ON tenant TO pfs_app;

-- ---------------------------------------------------------------------------
-- DEFECT 3 — pfs_app cannot log in, so nothing could ever run under the policies.
--
--   SELECT rolcanlogin FROM pg_roles WHERE rolname = 'pfs_app'  ->  false
--
-- 0002 creates the role NOLOGIN and grants it every table privilege. Its own header says the
-- application must connect as a non-superuser non-owner, and then leaves the only such role
-- unable to connect. The practical effect is that every deployment runs as the owner, where RLS
-- is skipped entirely.
--
-- The credential is deliberately NOT set here — a password in a migration is a committed secret.
-- The operator sets it once (`ALTER ROLE pfs_app PASSWORD ...`); the test harness does the same
-- against its own throwaway database.
ALTER ROLE pfs_app WITH LOGIN;

-- DEFECT 4, fixed in 0002 itself rather than here — its bare `CREATE ROLE pfs_app` is not
-- idempotent, and a role is CLUSTER-scoped while a migration ledger is DATABASE-scoped. Pointing
-- the migrations at a second database in the same cluster (the test harness does exactly this)
-- failed with `DuplicateObject: role "pfs_app" already exists`. Repaired in place because 0002 had
-- never been applied anywhere when the defect was found, so forward-only did not yet bind; if it
-- had been, the guard would live here instead.

-- ---------------------------------------------------------------------------
-- DEFECT 5 — with RLS on `api_token` and `app_user`, authentication is impossible.
--
-- The scope comes from the bearer token, so at lookup time `pfs.tenant_id` is necessarily unset.
-- Measured, as pfs_app, with nothing set:
--   SELECT pfs_current_tenant()   ->  NULL
--   SELECT count(*) FROM api_token ->  0
--   SELECT count(*) FROM app_user  ->  0
-- `tenant_id = NULL` is never true, so the policies are correct and the login path is
-- unreachable. The migration set as written could not have authenticated one request.
--
-- The fix is one narrow SECURITY DEFINER function rather than a hole in the policy: it takes a
-- token digest the caller must already hold and returns only that token's principal. It cannot
-- enumerate, it cannot be pointed at another table, and it is the only pre-scope read in the
-- system.
CREATE FUNCTION pfs_principal_for_token(p_token_sha256 text)
RETURNS TABLE (user_id text, tenant_id text, role text)
LANGUAGE sql
STABLE
SECURITY DEFINER
SET search_path = public, pg_temp
AS $$
  SELECT u.id, u.tenant_id, u.role
  FROM api_token t
  JOIN app_user u ON u.id = t.user_id
  WHERE t.token_sha256 = p_token_sha256
    AND NOT t.revoked
$$;

-- EXECUTE is granted to PUBLIC by default on a new function, which for a SECURITY DEFINER
-- function is a privilege escalation waiting for its first extra role.
REVOKE ALL ON FUNCTION pfs_principal_for_token(text) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION pfs_principal_for_token(text) TO pfs_app;

-- NOTE, not a fix: the function sees every row because its owner is the migration role, which is
-- superuser here. Under a non-superuser owner the FORCE ROW LEVEL SECURITY set by 0002 applies to
-- the owner too, and it would silently return nothing — a total auth outage with no error.
-- `SET row_security = off` is NOT the escape hatch: measured on this server as pfs_app it raises
-- `InsufficientPrivilege: query would be affected by row-level security policy for table
-- "app_user"` rather than lifting the policy. The real answer on such a deployment is to own this
-- function with a dedicated role holding BYPASSRLS and nothing else.
