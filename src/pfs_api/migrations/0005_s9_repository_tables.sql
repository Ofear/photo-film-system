-- S9 · the columns and tables the repository ports in `repositories.py` actually need.
--
-- Found the same way as 0004: by implementing PostgresXRepo against 0001-0003 and watching which
-- reads had nowhere to come from. Additive and forward-only (docs/08 §2).
--
-- ---------------------------------------------------------------------------
-- Columns missing from S9's own tables
-- ---------------------------------------------------------------------------

-- `ProjectRecord.asset_count` is written by DELETE /projects/{id}/assets/{assetId}
-- (routers/projects.py) and is a field of the wire `Project` schema, but 0001's `project` table has
-- no column for it, so a Postgres-backed ProjectRepo silently dropped it on every round trip.
ALTER TABLE project ADD COLUMN asset_count integer NOT NULL DEFAULT 0;

-- `Subscription.topups` collects the ledger row id of each renewal
-- (billing/service.py::renew). 0001's `subscription` table has no column for it, so every renewal
-- id was lost.
ALTER TABLE subscription ADD COLUMN topups text[] NOT NULL DEFAULT '{}';

-- Insertion order, which four reads depend on and which no existing column can supply.
--
-- `GateRepo.latest` is `matches[-1]` — the most recently WRITTEN approval, not the one with the
-- largest `at`. Two approvals can share an `at` to the microsecond under the fixed clock the whole
-- suite uses, and ordering by `id` is wrong on purpose here: gate ids are minted from two counters
-- (`gta_000001`, `gtb_000001`), so `gtb_000001` sorts before `gta_000002` and `history` would
-- return the two gates interleaved in the wrong order. Same reasoning for the ledger, whose
-- `recent()` is the reverse of insertion order and is what a dispute is read in.
ALTER TABLE consent_record ADD COLUMN seq bigserial;
ALTER TABLE gate_approval  ADD COLUMN seq bigserial;
ALTER TABLE credit_ledger  ADD COLUMN seq bigserial;

CREATE INDEX gate_approval_seq_idx  ON gate_approval (tenant_id, project_id, seq DESC);
CREATE INDEX credit_ledger_seq_idx  ON credit_ledger (tenant_id, seq DESC);

-- ---------------------------------------------------------------------------
-- Tables for the read models S9 holds but does not produce
-- ---------------------------------------------------------------------------
--
-- `records.py` splits its contents in two: rows S9 owns, and read models produced by S2/S3/S4/S6/S8
-- that S9 only projects onto the HTTP contract. 0001 has a table for none of the second kind, so
-- five of the twelve repository ports had nothing to persist into.
--
-- These tables are NOT the owning sections' tables. docs/03 §1 assigns `asset`, `asset_analysis`,
-- `policy_flag`, `route`, `segment`, `clip`, `transition_spec` and `generation` to S2/S3/S4/S6, and
-- docs/08 §2 forbids this section from creating or altering them. So each table here is named
-- `_projection`, holds what the API projects and nothing more, and is replaced in Wave 3 by a read
-- through the owning section's module — at which point these are dropped, not migrated.
--
-- Shape rule, applied consistently: a column for every field the API FILTERS, SORTS or COUNTS on;
-- jsonb for the nested structures it only ever fetches whole. The API never queries inside a
-- storyboard's clip list, so splitting it into `clip` rows would invent a schema this section is
-- not allowed to own — and would be a second, disagreeing copy of S4's.

-- One photo as Gate A shows it: a projection over S2's `asset`, S3's `asset_analysis` and S11's
-- `policy_flag`. `tone` is nullable with no default and no CHECK against the enum on purpose —
-- NULL means analysis could not classify the photo, and docs/05 §2.1 requires that to EXCLUDE
-- rather than degrade to 'neutral'. A CHECK listing today's tones would also make S3 adding one a
-- migration in S9's directory.
CREATE TABLE asset_projection (
  id             text PRIMARY KEY,
  tenant_id      text NOT NULL REFERENCES tenant(id),
  project_id     text NOT NULL REFERENCES project(id),
  thumbnail_key  text NOT NULL DEFAULT '',
  people_count   integer NOT NULL DEFAULT 0,
  faces_visible  boolean NOT NULL DEFAULT false,
  setting        text NOT NULL DEFAULT '',
  tone           text,
  quality_score  double precision NOT NULL DEFAULT 0,
  policy_flags   jsonb NOT NULL DEFAULT '[]',
  deleted        boolean NOT NULL DEFAULT false,
  deleted_reason text NOT NULL DEFAULT ''
);
CREATE INDEX asset_projection_project_idx ON asset_projection (tenant_id, project_id, id);

-- Gate A's output (S3). One row per project: `CurationRecord` is keyed by (tenant, project) in
-- every implementation, so the primary key says so instead of an id column nothing reads.
CREATE TABLE curation_projection (
  tenant_id           text NOT NULL REFERENCES tenant(id),
  project_id          text NOT NULL REFERENCES project(id),
  selected_asset_ids  text[] NOT NULL DEFAULT '{}',
  excluded_asset_ids  text[] NOT NULL DEFAULT '{}',
  PRIMARY KEY (tenant_id, project_id)
);

-- Gate B's content (S4), minus the quote — the quote is computed per request from `clips` and is
-- never stored, because a stored price can disagree with the pricing table that produced it.
CREATE TABLE storyboard_projection (
  tenant_id    text NOT NULL REFERENCES tenant(id),
  project_id   text NOT NULL REFERENCES project(id),
  clips        jsonb NOT NULL DEFAULT '[]',
  segments     jsonb NOT NULL DEFAULT '[]',
  validation   jsonb NOT NULL DEFAULT '[]',
  retry_factor double precision,
  devices      jsonb NOT NULL DEFAULT '[]',
  PRIMARY KEY (tenant_id, project_id)
);

-- A job's run state (S6). `status` and `created_at` are real columns because `JobRepo.active`
-- filters on the first and `_current_job_id` (routers/projects.py) breaks ties on the second;
-- `clips` is jsonb because the API only ever folds the whole list.
--
-- No FK to a `job` table and no CHECK on `status`: the state machine is docs/03 §3 and belongs to
-- S6. A CHECK here would mean S6 could not add a state without a migration in S9's directory, and
-- the failure would land on a running film.
CREATE TABLE job_projection (
  id                    text PRIMARY KEY,
  tenant_id             text NOT NULL REFERENCES tenant(id),
  project_id            text NOT NULL REFERENCES project(id),
  status                text NOT NULL,
  created_at            timestamptz NOT NULL,
  draft                 boolean NOT NULL DEFAULT true,
  retry_budget_per_clip integer NOT NULL DEFAULT 2,
  ceiling_credits       integer NOT NULL DEFAULT 0,
  paused_reason         text,
  clips                 jsonb NOT NULL DEFAULT '[]'
);
CREATE INDEX job_projection_project_idx ON job_projection (tenant_id, project_id);
CREATE INDEX job_projection_status_idx  ON job_projection (tenant_id, status);

-- A clip that hit the retry cap (S6/S7). One per (job, clip): a second escalation of the same clip
-- replaces the first, because it describes the same outstanding decision with a newer contact
-- sheet. The human's ANSWER is the append-only one, and that is `escalation_resolution` in 0003.
CREATE TABLE escalation_projection (
  tenant_id         text NOT NULL REFERENCES tenant(id),
  job_id            text NOT NULL,
  clip_id           text NOT NULL,
  explanation       text NOT NULL DEFAULT '',
  contact_sheet_key text NOT NULL DEFAULT '',
  options           jsonb NOT NULL DEFAULT '[]',
  PRIMARY KEY (tenant_id, job_id, clip_id)
);

-- A delivered file (S8). Keyed by (job, kind, resolution) rather than an id, because that triple
-- is what an encode ladder produces exactly one of, and re-running assembly must replace a
-- rendition rather than accumulate two rows pointing at different storage keys.
CREATE TABLE rendition_projection (
  tenant_id    text NOT NULL REFERENCES tenant(id),
  job_id       text NOT NULL,
  kind         text NOT NULL DEFAULT 'master',
  resolution   text NOT NULL,
  bitrate_kbps integer NOT NULL,
  codec        text NOT NULL,
  storage_key  text NOT NULL,
  seq          bigserial,
  PRIMARY KEY (tenant_id, job_id, kind, resolution)
);

-- ---------------------------------------------------------------------------
-- The same isolation the rest of the schema has
-- ---------------------------------------------------------------------------
ALTER TABLE asset_projection      ENABLE ROW LEVEL SECURITY;
ALTER TABLE curation_projection   ENABLE ROW LEVEL SECURITY;
ALTER TABLE storyboard_projection ENABLE ROW LEVEL SECURITY;
ALTER TABLE job_projection        ENABLE ROW LEVEL SECURITY;
ALTER TABLE escalation_projection ENABLE ROW LEVEL SECURITY;
ALTER TABLE rendition_projection  ENABLE ROW LEVEL SECURITY;

ALTER TABLE asset_projection      FORCE ROW LEVEL SECURITY;
ALTER TABLE curation_projection   FORCE ROW LEVEL SECURITY;
ALTER TABLE storyboard_projection FORCE ROW LEVEL SECURITY;
ALTER TABLE job_projection        FORCE ROW LEVEL SECURITY;
ALTER TABLE escalation_projection FORCE ROW LEVEL SECURITY;
ALTER TABLE rendition_projection  FORCE ROW LEVEL SECURITY;

CREATE POLICY asset_projection_tenant ON asset_projection
  USING (tenant_id = pfs_current_tenant()) WITH CHECK (tenant_id = pfs_current_tenant());
CREATE POLICY curation_projection_tenant ON curation_projection
  USING (tenant_id = pfs_current_tenant()) WITH CHECK (tenant_id = pfs_current_tenant());
CREATE POLICY storyboard_projection_tenant ON storyboard_projection
  USING (tenant_id = pfs_current_tenant()) WITH CHECK (tenant_id = pfs_current_tenant());
CREATE POLICY job_projection_tenant ON job_projection
  USING (tenant_id = pfs_current_tenant()) WITH CHECK (tenant_id = pfs_current_tenant());
CREATE POLICY escalation_projection_tenant ON escalation_projection
  USING (tenant_id = pfs_current_tenant()) WITH CHECK (tenant_id = pfs_current_tenant());
CREATE POLICY rendition_projection_tenant ON rendition_projection
  USING (tenant_id = pfs_current_tenant()) WITH CHECK (tenant_id = pfs_current_tenant());

GRANT SELECT, INSERT, UPDATE, DELETE ON asset_projection, curation_projection,
  storyboard_projection, job_projection, escalation_projection, rendition_projection TO pfs_app;

-- DEFECT 6 — 0002 grants tables and views and never grants a sequence. Nothing in 0001 used one,
-- so the omission was invisible; the `bigserial` columns added above need USAGE, and without it
-- every INSERT into gate_approval, consent_record, credit_ledger or rendition_projection fails
-- with `permission denied for sequence`. Applied to ALL sequences so a later additive migration
-- does not have to remember.
GRANT USAGE ON ALL SEQUENCES IN SCHEMA public TO pfs_app;
ALTER DEFAULT PRIVILEGES IN SCHEMA public GRANT USAGE ON SEQUENCES TO pfs_app;
