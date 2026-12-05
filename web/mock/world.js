/**
 * The mock world: an in-memory PFS that implements every operation in
 * `openapi.yaml`, including the paths that are easy to skip — 402 at both
 * enforcement points, gate rejection, escalation at the attempt cap, and
 * pause-on-balance mid-film.
 *
 * It stands in for S9 (`docs/08 §3`: "builds against the mock server generated
 * from openapi.yaml from day one — it never waits for S9"). It is deliberately
 * *not* a lenient fake: a fake that's easier than reality is a lie the consuming
 * section inherits (`CLAUDE.md`, working rules). So it enforces the entitlement
 * gate, requires a reason on a gate rejection (which re-planning genuinely acts
 * on), and reserves to the ceiling rather than the estimate. What it does *not*
 * do is second-guess an override: every rule is overridable and an empty
 * justification means "understood".
 *
 * Time is advanced by explicit ticks rather than timers, so a test gets the same
 * film every run. The HTTP server ticks on each `getJob` poll, which makes the
 * browser experience feel live without making the tests wall-clock dependent.
 *
 * NOTE ON THE CREDIT FORMULA: this file imports `src/domain/cost.js` so the
 * mock and the UI cannot disagree about a number the user is shown. That makes
 * "client agrees with mock" a plumbing test, not a proof of the arithmetic — the
 * arithmetic is tested directly against the figures in `docs/06 §5` instead.
 */

import {
  quoteForRoute,
  reservationPlan,
  creditsForGeneration,
  billingDecision,
  DRAFT_RESOLUTION,
  FINAL_RESOLUTION,
  RETRY_BUDGET,
} from "../src/domain/cost.js";
import {
  buildRoute,
  buildSegments,
  buildValidation,
  buildAssets,
  buildEscalation,
  buildRenditions,
  passingMetrics,
  failingMetrics,
  photoOrder,
  adjacentIn,
  replanRoute,
  buildDeviceOptions,
} from "./fixtures.js";

/** Scenario presets. Each one exists to make a specific path reachable. */
export const SCENARIOS = {
  /** Subscribed, funded: the full happy path through to delivery. */
  happy: { subscription: true, settled: 900, failingClips: [], drain: null },
  /** No subscription at all: Gate B approval must 402 with `no_subscription`. */
  no_subscription: { subscription: false, settled: 900, failingClips: [], drain: null },
  /** Subscribed but short: Gate B approval must 402 with the exact shortfall. */
  insufficient_credits: { subscription: true, settled: 40, failingClips: [], drain: null },
  /** One clip fails QC repeatedly and escalates at the approved cap. */
  escalation: { subscription: true, settled: 900, failingClips: ["clip_14"], drain: null },
  /**
   * The job pauses on balance mid-film, then resumes on a top-up.
   *
   * Reserving each segment's *ceiling* is specifically meant to make this
   * impossible from retries alone (`docs/06 §5.3`), so retries are the wrong way
   * to stage it. The mechanism that remains is the real one: a **concurrent**
   * draw on the same tenant's balance — another job, or the same user
   * regenerating elsewhere — which is exactly the overselling risk `available`
   * exists to bound (AC-M2-05). So the scenario drains the balance from outside
   * the job, mid-run.
   */
  runs_out_midway: {
    subscription: true,
    settled: 900,
    failingClips: [],
    drain: { atTick: 12, leave: 6, note: "another job in this account consumed credits" },
  },
};

let seq = 0;
const nextId = (prefix) => `${prefix}_${String(++seq).padStart(4, "0")}`;

export class MockWorld {
  /** @param {{scenario?: keyof typeof SCENARIOS, now?: () => string}} [opts] */
  constructor(opts = {}) {
    this.now = opts.now ?? (() => new Date().toISOString());
    this.reset(opts.scenario ?? "happy");
  }

  /** @param {string} name */
  reset(name = "happy") {
    const scenario = SCENARIOS[name];
    if (scenario === undefined) throw new Error(`unknown scenario: ${name}`);
    this.scenarioName = name;
    this.scenario = scenario;
    /** @type {Map<string, any>} */
    this.projects = new Map();
    /** @type {Map<string, any>} */
    this.jobs = new Map();
    /** @type {any[]} */
    this.ledger = [];
    this.consentRecords = [];
    this.credits = {
      settled: 0,
      open_reservations: 0,
      subscription: {
        plan: scenario.subscription ? "studio" : "none",
        active: scenario.subscription,
        monthly_allowance: scenario.subscription ? 600 : 0,
        renews_at: "2026-09-15T00:00:00Z",
      },
    };
    if (scenario.settled > 0) {
      this.#post("grant", scenario.settled, "scenario", name, `opening balance for scenario "${name}"`);
    }
    return this;
  }

  // -- credits ------------------------------------------------------------

  get available() {
    return this.credits.settled - this.credits.open_reservations;
  }

  /**
   * Append a ledger row.
   *
   * Sign convention, chosen once so the ledger reads straight down the column:
   * **`delta_credits` is always the change in the *available* balance.** So a
   * `reserve` is negative (available drops, settled does not move) and a
   * `release` is positive. `balance_after` stamps the available balance, matching
   * S9 (`docs/ccr/api-gate-reject-and-402.md §3`) so the web app and the API read
   * the field the same way.
   */
  #post(kind, delta, refType, refId, note, extra = {}) {
    if (kind === "reserve") this.credits.open_reservations += -delta;
    else if (kind === "release") this.credits.open_reservations -= delta;
    else this.credits.settled += delta;

    const row = {
      id: nextId("led"),
      ts: this.now(),
      delta_credits: delta,
      kind,
      ref_type: refType,
      ref_id: refId,
      balance_after: this.available,
      note,
      ...extra,
    };
    this.ledger.push(row);
    return row;
  }

  /** @returns {{reason: string, required_credits: number, available_credits: number, shortfall_credits: number}|null} */
  #entitlementFailure(required) {
    if (!this.credits.subscription.active) {
      return {
        reason: "no_subscription",
        required_credits: required,
        available_credits: this.available,
        shortfall_credits: Math.max(0, required - this.available),
      };
    }
    if (this.available < required) {
      return {
        reason: "insufficient_credits",
        required_credits: required,
        available_credits: this.available,
        shortfall_credits: required - this.available,
      };
    }
    return null;
  }

  // -- projects -----------------------------------------------------------

  /** @param {any} body */
  createProject(body = {}) {
    if (body.rights_attested !== true) {
      return {
        status: 422,
        body: {
          violations: [
            {
              rule_id: "consent",
              severity: "blocking",
              message: "rights_attested is blocking — the uploader must attest they hold rights and consent for the people depicted",
              suggested_repair: "tick the attestation before creating the project",
              overridden: false,
            },
          ],
        },
      };
    }
    if ((body.name ?? "").trim() === "") {
      return {
        status: 422,
        body: {
          violations: [
            { rule_id: "name", severity: "blocking", message: "name is required", suggested_repair: "give the project a name", overridden: false },
          ],
        },
      };
    }
    const id = nextId("prj");
    const project = {
      id,
      name: body.name,
      status: "created",
      policy_pack_id: body.policy_pack_id ?? "default",
      asset_count: 0,
      target_runtime_s: body.target_runtime_s ?? 165,
    };
    this.projects.set(id, project);
    this.consentRecords.push({ project_id: id, rights_attested: true, ts: this.now() });
    return { status: 201, body: this.#projectBody(project) };
  }

  #projectBody(p) {
    const body = { id: p.id, name: p.name, status: p.status, policy_pack_id: p.policy_pack_id, asset_count: p.asset_count };
    // Absent rather than null when no job is running (`openapi.yaml`), so a client
    // cannot mistake "no job" for "a job whose id is empty".
    if (p.job_id !== undefined) body.current_job_id = p.job_id;
    return body;
  }

  listProjects() {
    return { status: 200, body: [...this.projects.values()].map((p) => this.#projectBody(p)) };
  }

  /** @param {string} projectId @param {{fileCount?: number, driveFolderId?: string}} input */
  addAssets(projectId, input = {}) {
    const project = this.projects.get(projectId);
    if (project === undefined) return this.#notFound("project", projectId);
    const added = input.driveFolderId !== undefined ? 148 : (input.fileCount ?? 0);
    project.asset_count += added;
    // Ingest is not instantaneous; curation becomes available on the next tick.
    project.status = "ingesting";
    project.ingest_ticks = 0;
    return { status: 202, body: null };
  }

  /** @param {string} projectId @param {string} assetId */
  deleteAsset(projectId, assetId) {
    const project = this.projects.get(projectId);
    if (project === undefined) return this.#notFound("project", projectId);
    project.removed_assets = [...(project.removed_assets ?? []), assetId];
    project.asset_count = Math.max(0, project.asset_count - 1);
    if (project.curation !== undefined) {
      project.curation.selected = project.curation.selected.filter((a) => a.id !== assetId);
      project.curation.excluded = project.curation.excluded.filter((a) => a.id !== assetId);
    }
    return { status: 204, body: null };
  }

  // -- Gate A -------------------------------------------------------------

  /** @param {string} projectId */
  getCuration(projectId) {
    const project = this.projects.get(projectId);
    if (project === undefined) return this.#notFound("project", projectId);
    if (project.curation === undefined) project.curation = buildAssets(project.policy_pack_id);
    // Reaching Gate A is free and needs no subscription (AC-M2-06b).
    if (project.status === "ingesting") project.status = "awaiting_gate_a";
    return { status: 200, body: { selected: project.curation.selected, excluded: project.curation.excluded } };
  }

  /** @param {string} projectId @param {any} body */
  approveCuration(projectId, body = {}) {
    const project = this.projects.get(projectId);
    if (project === undefined) return this.#notFound("project", projectId);
    if (project.status !== "awaiting_gate_a") {
      return this.#conflict(`Gate A can only be decided from awaiting_gate_a, project is ${project.status}`);
    }
    if (body.reject === true) {
      if ((body.reason ?? "").trim() === "") {
        return this.#violation("reason", "rejecting Gate A requires a reason — it is recorded and re-curation acts on it");
      }
      // Rejection costs nothing: no reservation exists before Gate B (AC-M2-12).
      project.status = "ingesting";
      project.gate_a_rejections = [...(project.gate_a_rejections ?? []), { reason: body.reason, ts: this.now() }];
      project.curation = undefined;
      return { status: 200, body: null };
    }

    if (project.curation === undefined) project.curation = buildAssets(project.policy_pack_id);
    // No justification check. `gate_a.override_unjustified` no longer exists: an
    // empty justification means "understood" and is a complete answer. The actor
    // and the timestamp are what make the decision attributable.
    const overrides = body.overrides ?? [];
    project.gate_a_decision = {
      include_asset_ids: body.include_asset_ids ?? [],
      exclude_asset_ids: body.exclude_asset_ids ?? [],
      overrides,
      ts: this.now(),
    };
    project.status = "planning";
    project.plan_ticks = 0;
    return { status: 200, body: null };
  }

  // -- Gate B -------------------------------------------------------------

  /** @param {string} projectId */
  getStoryboard(projectId) {
    const project = this.projects.get(projectId);
    if (project === undefined) return this.#notFound("project", projectId);
    if (project.storyboard === undefined) {
      const route = buildRoute();
      project.storyboard = { route, segments: buildSegments(route), validation: buildValidation(route) };
    }
    if (project.status === "planning") project.status = "awaiting_gate_b";

    // The quote the server stands behind: the default cap, drafts at 768P.
    const quote = quoteForRoute(project.storyboard.route, {
      retryBudgetPerClip: RETRY_BUDGET.default,
      resolution: DRAFT_RESOLUTION,
    });
    return {
      status: 200,
      body: {
        route: project.storyboard.route,
        segments: project.storyboard.segments,
        validation: project.storyboard.validation,
        // Carried with the storyboard so the editor needs no second endpoint, and
        // NEVER filtered: `banned` means "the planner will never propose it", not
        // "the user may not pick it" (`DeviceOption.banned`, `AC-M2-18`).
        devices: buildDeviceOptions(),
        quote: {
          expected_credits: quote.expected_credits,
          ceiling_credits: quote.ceiling_credits,
          currency_estimate: `$${(quote.expected_credits * 0.45).toFixed(0)}-${(quote.ceiling_credits * 0.45).toFixed(0)}`,
          // The basis, so the client can say whether a figure is still the
          // server's or was recomputed for a different cap.
          retry_budget_per_clip: RETRY_BUDGET.default,
          retry_factor: quote.retry_factor,
          resolution: DRAFT_RESOLUTION,
          per_clip: quote.per_clip.map((c) => ({
            clip_id: c.clip_id,
            credits_per_attempt: c.credits_per_attempt,
            ceiling_credits: c.ceiling_credits,
          })),
        },
      },
    };
  }

  /**
   * The storyboard editor's write-back (`AC-M2-17`). Free — nothing is generated.
   *
   * **Assumed, not contracted.** The endpoint is being built in `src/pfs_api/` in
   * parallel; the URL and method this answers on are declared in one place,
   * `web/src/api/storyboard-edit.js`, and the mock reads that same declaration so
   * the two cannot drift. It is a mock of a real planner and not the planner: it
   * honours the user's order and choices *verbatim*, which is the behaviour that
   * actually matters to the screen, and it re-derives durations, prompts and
   * advisories from the fixtures rather than routing anything.
   *
   * @param {string} projectId @param {any} body
   */
  editStoryboard(projectId, body = {}) {
    const project = this.projects.get(projectId);
    if (project === undefined) return this.#notFound("project", projectId);
    if (project.storyboard === undefined) {
      return this.#conflict("there is no storyboard to edit yet — plan one first");
    }

    const previous = project.storyboard.route;
    const order = Array.isArray(body.photo_order) && body.photo_order.length > 0 ? body.photo_order : photoOrder(previous);

    // `photo_order` must be a **permutation**, and each of the three ways it can
    // fail to be one is refused rather than repaired — `openapi.yaml` is explicit
    // that every repair here is silent data loss. An omission is the dangerous one:
    // it would drop a photo the user still has selected out of their film with
    // nobody saying so. Deselecting at Gate A is how a photo leaves, because there
    // the drop is recorded as a decision.
    const known = new Set(photoOrder(previous));
    const unknown = order.filter((id) => !known.has(id));
    if (unknown.length > 0) {
      return this.#violation("photo_order", `names photos that are not in the selection: ${unknown.join(", ")}`);
    }
    const repeats = order.filter((id, i) => order.indexOf(id) !== i);
    if (repeats.length > 0) {
      return this.#violation("photo_order", `repeats a photo: ${[...new Set(repeats)].join(", ")}`);
    }
    const missing = [...known].filter((id) => !order.includes(id));
    if (missing.length > 0) {
      return this.#violation(
        "photo_order",
        `omits ${missing.length} selected photo(s): ${missing.join(", ")}. Reorder them, or deselect at Gate A so the drop is recorded as a decision`,
      );
    }

    const choices = new Map((body.join_choices ?? []).map((c) => [`${c.from_photo}->${c.to_photo}`, c]));
    // A repeated join is a client bug, not something to merge — the planner says so
    // in `_index_choices`, and a mock that quietly took the last one would hide it.
    if (choices.size !== (body.join_choices ?? []).length) {
      return this.#violation("join_choices", "two choices name the same pair of photos");
    }
    const stale = [...choices.values()].filter(
      (c) => !adjacentIn(order, c.from_photo, c.to_photo),
    );
    if (stale.length > 0) {
      return this.#violation(
        "join_choices",
        `these photos are not next to each other in photo_order: ${stale.map((c) => `${c.from_photo}->${c.to_photo}`).join(", ")}`,
      );
    }

    const route = replanRoute(order, previous, choices);
    project.storyboard = {
      route,
      segments: buildSegments(route),
      validation: buildValidation(route),
    };
    // Editing is not approving: the project stays at the gate.
    if (project.status === "planning") project.status = "awaiting_gate_b";
    return this.getStoryboard(projectId);
  }

  /** @param {string} projectId @param {any} body */
  approveStoryboard(projectId, body = {}) {
    const project = this.projects.get(projectId);
    if (project === undefined) return this.#notFound("project", projectId);
    if (project.status !== "awaiting_gate_b") {
      return this.#conflict(`Gate B can only be decided from awaiting_gate_b, project is ${project.status}`);
    }

    if (body.reject === true) {
      if ((body.reason ?? "").trim() === "") {
        return this.#violation("reason", "rejecting Gate B requires a reason — planning acts on it");
      }
      // Free, and no cap is required on a rejection (`openapi.yaml`).
      project.status = "planning";
      project.storyboard = undefined;
      project.gate_b_rejections = [...(project.gate_b_rejections ?? []), { reason: body.reason, ts: this.now() }];
      return { status: 200, body: null };
    }

    const cap = body.retry_budget_per_clip;
    if (cap === undefined) {
      return this.#violation("retry_budget_per_clip", "required unless reject is true — attempts are billed, so the cap must be chosen explicitly");
    }
    if (!Number.isInteger(cap) || cap < RETRY_BUDGET.min || cap > RETRY_BUDGET.max) {
      return this.#violation("retry_budget_per_clip", `must be an integer between ${RETRY_BUDGET.min} and ${RETRY_BUDGET.max}`);
    }
    // Nothing about `overrides` is refused. Every rule V1-V12 is overridable, and
    // an empty value means "understood" — a complete answer, per `openapi.yaml`.
    // `gate_b.override_unjustified` no longer exists.

    const quote = quoteForRoute(project.storyboard.route, { retryBudgetPerClip: cap, resolution: DRAFT_RESOLUTION });

    // Gate B approval is an enforcement point of the hard paywall (docs/06 §5.0):
    // free access ends exactly here.
    const failure = this.#entitlementFailure(quote.ceiling_credits);
    if (failure !== null) return { status: 402, body: failure };

    if (body.accept_ceiling_credits !== undefined && body.accept_ceiling_credits < quote.ceiling_credits) {
      return this.#violation(
        "accept_ceiling_credits",
        `the ceiling is ${quote.ceiling_credits} credits at a cap of ${cap}, but approval agreed to only ${body.accept_ceiling_credits}`,
      );
    }

    project.gate_b_decision = { retry_budget_per_clip: cap, overrides: body.overrides ?? {}, quote, ts: this.now() };
    project.status = "generating";
    return { status: 200, body: null };
  }

  // -- jobs ---------------------------------------------------------------

  /** @param {any} body */
  createJob(body = {}) {
    const project = this.projects.get(body.project_id);
    if (project === undefined) return this.#notFound("project", body.project_id);
    if (project.gate_b_decision === undefined) {
      return this.#conflict("Gate B must be approved before a job can start — that is where credits are committed");
    }

    const draft = body.draft !== false;
    const resolution = draft ? DRAFT_RESOLUTION : FINAL_RESOLUTION;
    const cap = project.gate_b_decision.retry_budget_per_clip;
    const quote = quoteForRoute(project.storyboard.route, { retryBudgetPerClip: cap, resolution });

    const failure = this.#entitlementFailure(quote.ceiling_credits);
    if (failure !== null) return { status: 402, body: failure };

    const id = nextId("job");
    const job = {
      id,
      project_id: project.id,
      status: "generating",
      paused_reason: undefined,
      draft,
      resolution,
      retry_budget_per_clip: cap,
      quote,
      segments: reservationPlan(project.storyboard.segments, quote),
      reserved_segments: new Set(),
      clips: project.storyboard.route.map((c) => ({
        clip_id: c.clip_id,
        status: "planned",
        attempt: 0,
        duration_s: c.duration_s,
        resolution,
        preview_url: undefined,
        contact_sheet_url: undefined,
        qc: undefined,
      })),
      spend: { credits_consumed: 0, credits_reserved: 0, ceiling_credits: quote.ceiling_credits },
      escalations: [],
      ticks: 0,
    };
    this.jobs.set(id, job);
    project.job_id = id;
    return { status: 202, body: this.#jobBody(job) };
  }

  /** @param {string} jobId */
  getJob(jobId) {
    const job = this.jobs.get(jobId);
    if (job === undefined) return this.#notFound("job", jobId);
    return { status: 200, body: this.#jobBody(job) };
  }

  /** @param {string} jobId */
  cancelJob(jobId) {
    const job = this.jobs.get(jobId);
    if (job === undefined) return this.#notFound("job", jobId);
    job.status = "cancelled";
    this.#releaseAll(job, "job cancelled");
    return { status: 202, body: null };
  }

  #jobBody(job) {
    const count = (s) => job.clips.filter((c) => c.status === s).length;
    return {
      id: job.id,
      project_id: job.project_id,
      status: job.status,
      paused_reason: job.paused_reason,
      progress: {
        clips_total: job.clips.length,
        clips_accepted: count("accepted"),
        clips_generating: count("generating") + count("queued") + count("qc"),
        clips_escalated: count("escalated"),
      },
      spend: { ...job.spend, credits_reserved: this.credits.open_reservations },
      clips: job.clips.map((c) => ({
        clip_id: c.clip_id,
        status: c.status,
        attempt: c.attempt,
        preview_url: c.preview_url,
        contact_sheet_url: c.contact_sheet_url,
        // The two halves of an attempt's price, so a regeneration can be quoted
        // from this response alone.
        duration_s: c.duration_s,
        resolution: c.resolution ?? job.resolution,
        qc: c.qc,
      })),
    };
  }

  /** @param {string} jobId */
  listEscalations(jobId) {
    const job = this.jobs.get(jobId);
    if (job === undefined) return this.#notFound("job", jobId);
    return { status: 200, body: job.escalations };
  }

  /** @param {string} jobId */
  listRenders(jobId) {
    const job = this.jobs.get(jobId);
    if (job === undefined) return this.#notFound("job", jobId);
    if (job.status !== "complete") {
      return { status: 200, body: [] };
    }
    return { status: 200, body: buildRenditions() };
  }

  /**
   * A user-requested regeneration. Always charged — this is taste, not a defect
   * (`openapi.yaml`) — so it is an enforcement point too.
   *
   * @param {string} jobId @param {string} clipId @param {any} body
   */
  regenerateClip(jobId, clipId, body = {}) {
    const job = this.jobs.get(jobId);
    if (job === undefined) return this.#notFound("job", jobId);
    const clip = job.clips.find((c) => c.clip_id === clipId);
    if (clip === undefined) return this.#notFound("clip", clipId);

    const plan = job.quote.per_clip.find((p) => p.clip_id === clipId);
    const cost = plan?.credits_per_attempt ?? creditsForGeneration(5, job.resolution);
    const failure = this.#entitlementFailure(cost);
    if (failure !== null) return { status: 402, body: failure };

    this.#post("reserve", -cost, "clip", clipId, `regeneration requested: ${body.note ?? "no note"}`);
    clip.status = "queued";
    clip.attempt = 0;
    clip.qc = undefined;
    clip.preview_url = undefined;
    clip.forced_device_family = body.device_family;
    clip.user_regenerated = true;
    // A regenerated clip must be able to fail and escalate again, but the
    // scenario's scripted failure is not repeated for a device the user chose.
    clip.exempt_from_scripted_failure = body.device_family !== undefined;
    job.escalations = job.escalations.filter((e) => e.clip_id !== clipId);
    // Resolving the thing the job was waiting for resumes it — otherwise the
    // film sits paused with nothing left to decide.
    if (job.status === "complete" || (job.status === "paused" && job.paused_reason === "awaiting_input")) {
      job.status = "generating";
      job.paused_reason = undefined;
    }
    return { status: 202, body: null };
  }

  /**
   * Resolve an escalation without generating — free, per `openapi.yaml`.
   *
   * `accept_as_is` keeps the clip despite its QC verdict (AC-G-04's case);
   * `drop_clip` removes the beat from the film. Both write a zero-credit ledger
   * row carrying the human's justification, because the decision is a judgement
   * recorded against the actor, and both un-pause a job that was waiting on it.
   *
   * @param {string} jobId @param {string} clipId @param {any} body
   */
  resolveEscalation(jobId, clipId, body = {}) {
    const job = this.jobs.get(jobId);
    if (job === undefined) return this.#notFound("job", jobId);
    const clip = job.clips.find((c) => c.clip_id === clipId);
    if (clip === undefined) return this.#notFound("clip", clipId);

    if (!["accept_as_is", "drop_clip"].includes(body.decision)) {
      return this.#violation("decision", "decision must be accept_as_is or drop_clip");
    }
    // 409, not 422: the body is well-formed, the clip is simply not in a state
    // that has anything to resolve.
    if (clip.status !== "escalated") {
      return this.#conflict(`clip ${clipId} is ${clip.status}, not escalated — there is nothing to resolve`);
    }

    const reason = (body.justification ?? "").trim();
    if (body.decision === "accept_as_is") {
      clip.status = "accepted";
      clip.accepted_as_is = true;
      // The verdict is not rewritten to `pass` — the clip was accepted *despite*
      // it, and erasing the measurement would erase why the decision was needed.
      if (clip.qc !== undefined) clip.qc.accepted_despite_verdict = true;
    } else {
      clip.status = "rejected";
      clip.dropped = true;
    }
    this.#post(
      "adjustment",
      0,
      "clip",
      clipId,
      `escalation resolved as ${body.decision}${reason === "" ? "" : `: ${reason}`}`,
      { decision: body.decision, justification: reason === "" ? undefined : reason },
    );

    job.escalations = job.escalations.filter((e) => e.clip_id !== clipId);
    if (job.status === "paused" && job.paused_reason === "awaiting_input") {
      job.status = "generating";
      job.paused_reason = undefined;
    }
    return { status: 200, body: null };
  }

  // -- credits API --------------------------------------------------------

  getCredits() {
    return {
      status: 200,
      body: {
        settled: this.credits.settled,
        available: this.available,
        open_reservations: this.credits.open_reservations,
        subscription: { ...this.credits.subscription },
      },
    };
  }

  /** @param {{limit?: number}} query */
  getLedger(query = {}) {
    const limit = query.limit ?? 50;
    return { status: 200, body: this.ledger.slice(-limit).reverse() };
  }

  /** Not in the contract — a mock control so the billing screens are exercisable. */
  topUp(credits) {
    this.#post("subscription_topup", credits, "topup", nextId("top"), `topped up ${credits} credits`);
    return { status: 200, body: this.getCredits().body };
  }

  /** Not in the contract — a mock control for the no-subscription path. */
  subscribe(plan = "studio") {
    this.credits.subscription = { plan, active: true, monthly_allowance: 600, renews_at: "2026-09-15T00:00:00Z" };
    if (this.credits.settled === 0) this.#post("grant", 600, "subscription", plan, `${plan} plan monthly allowance`);
    return { status: 200, body: this.getCredits().body };
  }

  // -- the clock ----------------------------------------------------------

  /**
   * Advance the world one step. Ingest and planning finish, then up to two clips
   * progress per tick so segments visibly run in parallel.
   */
  tick() {
    for (const project of this.projects.values()) {
      if (project.status === "ingesting" && (project.ingest_ticks ?? 0) >= 1) project.status = "awaiting_gate_a";
      else if (project.status === "ingesting") project.ingest_ticks = (project.ingest_ticks ?? 0) + 1;
      if (project.status === "planning" && (project.plan_ticks ?? 0) >= 1) project.status = "awaiting_gate_b";
      else if (project.status === "planning") project.plan_ticks = (project.plan_ticks ?? 0) + 1;
    }
    for (const job of this.jobs.values()) this.#tickJob(job);
    return this;
  }

  #tickJob(job) {
    if (["complete", "cancelled", "failed", "paused"].includes(job.status)) {
      if (job.status === "paused" && job.paused_reason === "balance" && this.available > 0) {
        // Resumed by a top-up: the job holds its place rather than failing.
        job.status = "generating";
        job.paused_reason = undefined;
      } else {
        return;
      }
    }

    const drain = this.scenario.drain;
    if (drain !== null && job.ticks === drain.atTick && !job.drained) {
      job.drained = true;
      // Never drains past `available`: a competing job is subject to the same
      // check, so it cannot take credits this job has already reserved. That is
      // the whole purpose of authorising on `available` rather than `settled`.
      const take = Math.min(this.credits.settled, this.available) - drain.leave;
      if (take > 0) this.#post("consume", -take, "other_job", "job_elsewhere", drain.note, { vendor_charged: true });
    }

    // Fund the segments about to run. Segments generate in parallel, so up to two
    // are funded at a time; a segment that cannot be reserved **pauses** the job
    // rather than failing mid-chain (`docs/06 §5.0`), because with chaining a
    // mid-chain stop means the rest of the film cannot be generated at all.
    const openSegments = job.segments.filter((s) => !this.#segmentAccepted(job, s));
    for (const seg of openSegments.slice(0, 2)) {
      if (!this.#reserveSegment(job, seg)) return; // paused on balance
    }
    const fundedClipIds = new Set(openSegments.slice(0, 2).flatMap((s) => s.clip_ids));

    let moved = 0;
    for (const clip of job.clips) {
      if (moved >= 2) break;
      if (["accepted", "escalated", "rejected"].includes(clip.status)) continue;
      // A clip in an unfunded segment waits; it must not generate on credit that
      // was never reserved.
      if (!fundedClipIds.has(clip.clip_id) && clip.user_regenerated !== true) continue;

      if (clip.status === "planned" || clip.status === "queued") {
        if (!this.#chargeAttempt(job, clip)) return; // paused on balance
        clip.status = "generating";
        clip.attempt += 1;
        moved++;
      } else if (clip.status === "generating") {
        clip.status = "qc";
        moved++;
      } else if (clip.status === "qc") {
        this.#judge(job, clip);
        moved++;
      }
    }

    // A dropped clip is settled, not outstanding: a film whose remaining clips are
    // all accepted or deliberately dropped is finished.
    const settled = (c) => c.status === "accepted" || c.dropped === true;
    if (job.clips.every(settled)) {
      this.#releaseAll(job, "film complete — unused ceiling released");
      job.status = "complete";
    } else if (job.clips.every((c) => settled(c) || c.status === "escalated")) {
      // Escalations never silently continue (docs/06 §5.2 ①).
      job.status = "paused";
      job.paused_reason = "awaiting_input";
    }
    job.ticks++;
  }

  /** Charge one attempt, or pause the job on balance. */
  #chargeAttempt(job, clip) {
    const plan = job.quote.per_clip.find((p) => p.clip_id === clip.clip_id);
    const cost = plan?.credits_per_attempt ?? 0;
    if (this.credits.settled < cost) {
      job.status = "paused";
      job.paused_reason = "balance";
      // Recorded but no money moves: the reservation is deliberately retained so
      // the chain can resume where it stopped rather than fail dirty
      // (`docs/06 §5.0`, AC-M1-07).
      this.#post("adjustment", 0, "job", job.id, "paused on balance mid-film; reservation retained so the chain can resume");
      return false;
    }
    // Consuming draws down the reservation this segment already holds.
    this.#post("consume", -cost, "clip", clip.clip_id, `attempt ${clip.attempt + 1} generated`, { vendor_charged: true });
    if (this.credits.open_reservations >= cost) this.#post("release", cost, "clip", clip.clip_id, "reservation consumed");
    job.spend.credits_consumed += cost;
    return true;
  }

  /** Apply the scenario's scripted QC verdict and the attempt cap. */
  #judge(job, clip) {
    const scripted =
      this.scenario.failingClips.includes(clip.clip_id) && clip.exempt_from_scripted_failure !== true;

    if (!scripted) {
      clip.qc = { verdict: "pass", metrics: passingMetrics(clip.clip_id.length + clip.attempt) };
      clip.status = "accepted";
      clip.preview_url = `/mock-assets/previews/${clip.clip_id}.mp4`;
      clip.contact_sheet_url = `/mock-assets/contact-sheet/${clip.clip_id}.jpg`;
      return;
    }

    clip.qc = { verdict: "repair", metrics: failingMetrics() };
    clip.contact_sheet_url = `/mock-assets/contact-sheet/${clip.clip_id}.jpg`;
    clip.preview_url = `/mock-assets/previews/${clip.clip_id}.mp4`;
    if (clip.attempt >= job.retry_budget_per_clip) {
      clip.status = "escalated";
      clip.qc.verdict = "escalate";
      if (!job.escalations.some((e) => e.clip_id === clip.clip_id)) {
        job.escalations.push(buildEscalation(clip.clip_id));
      }
    } else {
      clip.status = "queued"; // auto-repair — and the retry is charged
    }
  }

  /** Every clip of this segment is accepted, so it needs no further funding. */
  #segmentAccepted(job, seg) {
    return seg.clip_ids.every((id) => {
      const clip = job.clips.find((c) => c.clip_id === id);
      return clip === undefined || clip.status === "accepted" || clip.dropped === true;
    });
  }

  /**
   * Reserve a segment's **ceiling**, not its estimate (`docs/06 §5.3`): a user
   * holding exactly the expected balance would otherwise stall on the first
   * retry. Returns false — and pauses the job — when the reservation cannot be
   * taken.
   */
  #reserveSegment(job, seg) {
    if (job.reserved_segments.has(seg.ordinal)) return true;
    if (this.available < seg.reserve_credits) {
      job.status = "paused";
      job.paused_reason = "balance";
      this.#post(
        "adjustment",
        0,
        "segment",
        `${job.id}:${seg.ordinal}`,
        `paused on balance: segment ${seg.ordinal} needs ${seg.reserve_credits} credits and ${this.available} are available. Reservations already taken are retained so the chain resumes where it stopped.`,
      );
      return false;
    }
    this.#post("reserve", -seg.reserve_credits, "segment", `${job.id}:${seg.ordinal}`, `segment ${seg.ordinal} ceiling reserved`);
    job.reserved_segments.add(seg.ordinal);
    return true;
  }

  #releaseAll(job, note) {
    if (this.credits.open_reservations > 0) {
      this.#post("release", this.credits.open_reservations, "job", job.id, note);
    }
  }

  // -- error shapes -------------------------------------------------------

  #notFound(kind, id) {
    return { status: 404, body: { violations: [{ rule_id: "not_found", severity: "blocking", message: `${kind} ${id} not found`, overridden: false }] } };
  }

  #conflict(message) {
    return { status: 409, body: { violations: [{ rule_id: "state", severity: "blocking", message, overridden: false }] } };
  }

  #violation(ruleId, message) {
    return { status: 422, body: { violations: [{ rule_id: ruleId, severity: "blocking", message, suggested_repair: null, overridden: false }] } };
  }

  /**
   * Dispatch by operationId. The HTTP layer only routes and parses; every
   * behaviour lives here, so the world is testable without a socket.
   *
   * @param {string} operationId
   * @param {{params?: Record<string,string>, body?: any, query?: any, fileCount?: number}} req
   */
  handle(operationId, req = {}) {
    const p = req.params ?? {};
    switch (operationId) {
      case "createProject":
        return this.createProject(req.body);
      case "listProjects":
        return this.listProjects();
      case "addAssets":
        return this.addAssets(p.projectId, { fileCount: req.fileCount, driveFolderId: req.body?.drive_folder_id });
      case "deleteAsset":
        return this.deleteAsset(p.projectId, p.assetId);
      case "getCuration":
        return this.getCuration(p.projectId);
      case "approveCuration":
        return this.approveCuration(p.projectId, req.body);
      case "getStoryboard":
        return this.getStoryboard(p.projectId);
      case "approveStoryboard":
        return this.approveStoryboard(p.projectId, req.body);
      case "editStoryboard":
        return this.editStoryboard(p.projectId, req.body);
      case "createJob":
        return this.createJob(req.body);
      case "getJob":
        return this.getJob(p.jobId);
      case "cancelJob":
        return this.cancelJob(p.jobId);
      case "regenerateClip":
        return this.regenerateClip(p.jobId, p.clipId, req.body);
      case "resolveEscalation":
        return this.resolveEscalation(p.jobId, p.clipId, req.body);
      case "listEscalations":
        return this.listEscalations(p.jobId);
      case "listRenders":
        return this.listRenders(p.jobId);
      case "getCredits":
        return this.getCredits();
      case "getLedger":
        return this.getLedger(req.query);
      default:
        return { status: 501, body: { violations: [{ rule_id: "not_implemented", severity: "blocking", message: `mock has no handler for ${operationId}`, overridden: false }] } };
    }
  }
}
