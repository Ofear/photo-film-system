-- S9 · escalation_resolution — a human's decision on a clip the QC engine escalated.
--
-- Additive and forward-only (docs/08 §2). Not executed in this build;
-- InMemoryEscalationResolutionRepo implements the same shape and the same tenant predicate.
--
-- Owned by S9 even though the *escalation* is not: S6/S7 raise one, a person resolves it. That is why
-- there is no FK to an escalation table here — those rows belong to another section.
--
-- The row is the audit trail for a human overruling a machine verdict. AC-G-04 keeps clip_14 (41%
-- frozen) and clip_16b (0.67s of black) in the reference film on exactly these grounds, so the actor
-- and the justification are the point of the table, not metadata on it.

CREATE TABLE escalation_resolution (
  id            text PRIMARY KEY,
  tenant_id     text NOT NULL REFERENCES tenant(id),
  job_id        text NOT NULL,
  clip_id       text NOT NULL,
  decision      text NOT NULL CHECK (decision IN ('accept_as_is', 'drop_clip')),
  actor         text NOT NULL REFERENCES app_user(id),
  at            timestamptz NOT NULL,
  justification text NOT NULL DEFAULT '',
  -- The zero-credit adjustment row carrying the human's words. NOT NULL because the table is
  -- append-only: a column that could not be filled in later would be a permanently empty one.
  ledger_row_id text NOT NULL REFERENCES credit_ledger(id),
  -- One decision per clip. A second judgement would leave two justifications for the same clip and
  -- no way to tell which one shipped it, so a repeat is refused with a 409 rather than overwritten.
  UNIQUE (tenant_id, job_id, clip_id)
);
CREATE INDEX escalation_resolution_job_idx ON escalation_resolution (tenant_id, job_id);

-- A judgement on the record is not re-decided or unmade, so the table is append-only like the
-- ledger it points at.
CREATE RULE escalation_resolution_no_update AS ON UPDATE TO escalation_resolution DO INSTEAD NOTHING;
CREATE RULE escalation_resolution_no_delete AS ON DELETE TO escalation_resolution DO INSTEAD NOTHING;

ALTER TABLE escalation_resolution ENABLE ROW LEVEL SECURITY;
-- FORCE so the owner is subject to the policy too (see 0002).
ALTER TABLE escalation_resolution FORCE ROW LEVEL SECURITY;

CREATE POLICY escalation_resolution_read ON escalation_resolution FOR SELECT
  USING (tenant_id = pfs_current_tenant());
CREATE POLICY escalation_resolution_append ON escalation_resolution FOR INSERT
  WITH CHECK (tenant_id = pfs_current_tenant());

GRANT SELECT, INSERT ON escalation_resolution TO pfs_app;
