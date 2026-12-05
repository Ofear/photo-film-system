/**
 * Local adaptation between the contract and the screens.
 *
 * This file used to hold three workarounds for contract gaps. **All three are
 * gone**, because S1 accepted both CCRs in full:
 *
 *   - `jobIndex` — a `localStorage` map of project -> job, needed because a running
 *     job was unreachable after a reload. Deleted: `Project.current_job_id`.
 *   - the pricing half of `joinClipPlans` — needed because `ClipStatus` had no
 *     duration. Deleted: `ClipStatus.duration_s` and `.resolution`.
 *   - the `Violation.message` substring join, in `domain/storyboard.js`. Deleted:
 *     `Violation.clip_id`.
 *
 * What remains is not adaptation but ordinary presentation: deriving the paid/free
 * split (a pricing decision, which `openapi.yaml` correctly has no opinion about),
 * and joining a job's clips to their plans for the human-readable beat line.
 *
 * CCRs, both RESOLVED:
 *   docs/ccr/web-gate-b-quote-basis-and-clip-cost.md
 *   docs/ccr/web-cannot-find-a-projects-job.md
 */

import { MEASURED_RETRY_FACTOR, DRAFT_RESOLUTION, RETRY_BUDGET, quoteForRoute } from "../domain/cost.js";

/**
 * Operations that are free, per `docs/06 §5.0`. Derived from the doc rather than
 * the contract because `openapi.yaml` has no notion of a paid operation — which
 * is correct: whether an operation costs money is a pricing decision, not an
 * HTTP fact. Listed exhaustively so a new operation cannot default to "free".
 */
export const PAYWALL_FREE_OPERATIONS = [
  "createProject",
  "listProjects",
  "addAssets",
  "deleteAsset",
  "getCuration",
  "approveCuration",
  "getStoryboard",
  "getJob",
  "cancelJob",
  "listEscalations",
  // Free by design: accepting a flawed clip or dropping it generates nothing, so
  // there is nothing to pass through. Before this endpoint existed the only way
  // to clear an escalation was to pay for another attempt.
  "resolveEscalation",
  "listRenders",
  "getCredits",
  "getLedger",
  // Free for the same reason `resolveEscalation` is: saving the user's running
  // order and transitions generates nothing and reserves nothing. The editor's
  // whole value is that changing your mind before Gate B costs you nothing —
  // charging for a re-plan would put a price on exactly the step that stops the
  // expensive mistake. `openapi.yaml` says the same in its own words on
  // `editStoryboard`: free access ends *exactly* at Gate B approval.
  "editStoryboard",
];

/**
 * The paid side of the boundary. `approveStoryboard` is here because Gate B
 * approval is where credits are committed — free access ends exactly there
 * (AC-M2-06b), not at `createJob`.
 */
export const PAYWALL_PAID_OPERATIONS = ["approveStoryboard", "createJob", "regenerateClip"];

/** Sanity: the two lists must together cover every operation in the contract. */
export function paywallCoverage(operationIds) {
  const known = new Set([...PAYWALL_FREE_OPERATIONS, ...PAYWALL_PAID_OPERATIONS]);
  return {
    missing: operationIds.filter((id) => !known.has(id)),
    unknown: [...known].filter((id) => !operationIds.includes(id)),
  };
}

/**
 * The Gate B quote, for the cap the user is currently looking at.
 *
 * `quote` now declares its own basis — `retry_budget_per_clip`, `retry_factor`,
 * `resolution` and a `per_clip` breakdown — so the server's figures are used
 * whenever the selected cap matches the quoted one, and recomputed from that same
 * declared basis otherwise.
 *
 * The `basis` label stays, at S1's request and on its own merits: it remains true
 * that the user is sometimes reading a number the browser worked out, and saying
 * so is the part that protects them. Recomputation is now *faithful* rather than
 * merely plausible — it reuses the server's own `retry_factor` and `resolution`
 * instead of assuming the measured defaults.
 *
 * @param {{route?: any[], quote?: any}} storyboard
 * @param {{retryBudgetPerClip?: number, resolution?: string}} [opts]
 */
export function quoteForGateB(storyboard, opts = {}) {
  const server = storyboard?.quote ?? {};
  const quotedCap = server.retry_budget_per_clip ?? RETRY_BUDGET.default;
  const cap = opts.retryBudgetPerClip ?? quotedCap;
  // Prefer the server's stated basis over our own defaults — that is the whole
  // point of it having stated one.
  const resolution = opts.resolution ?? server.resolution ?? DRAFT_RESOLUTION;
  const retryFactor = server.retry_factor ?? MEASURED_RETRY_FACTOR;

  const local = quoteForRoute(storyboard?.route ?? [], {
    retryBudgetPerClip: cap,
    resolution,
    retryFactor,
  });

  const serverApplies =
    cap === quotedCap &&
    server.ceiling_credits !== undefined &&
    (server.resolution === undefined || server.resolution === resolution);

  return {
    ...local,
    expected_credits: serverApplies ? (server.expected_credits ?? local.expected_credits) : local.expected_credits,
    ceiling_credits: serverApplies ? server.ceiling_credits : local.ceiling_credits,
    per_clip: serverApplies && Array.isArray(server.per_clip) && server.per_clip.length > 0 ? mergePerClip(local.per_clip, server.per_clip) : local.per_clip,
    currency_estimate: serverApplies ? (server.currency_estimate ?? null) : null,
    basis: serverApplies ? "server" : "recomputed_locally",
    /** Shown as a footnote whenever the figures are not the server's own. */
    basis_note: serverApplies
      ? `Quoted by the server for an attempt cap of ${quotedCap} at ${String(resolution).toUpperCase()}, at a retry factor of ${retryFactor}.`
      : `Recalculated in the browser for a cap of ${cap}, using the server's own retry factor of ${retryFactor} at ${String(resolution).toUpperCase()}. The server quoted a cap of ${quotedCap}.`,
    quoted_cap: quotedCap,
    server_quote: server,
  };
}

/**
 * Take the server's per-clip figures where it gave them, keeping our own
 * `hard_ceiling_credits` (a client-side guard rail the contract does not carry).
 */
function mergePerClip(local, server) {
  const byId = new Map(server.map((c) => [c.clip_id, c]));
  return local.map((clip) => {
    const s = byId.get(clip.clip_id);
    if (s === undefined) return clip;
    return {
      ...clip,
      credits_per_attempt: s.credits_per_attempt ?? clip.credits_per_attempt,
      ceiling_credits: s.ceiling_credits ?? clip.ceiling_credits,
    };
  });
}

/**
 * Join a job's clips to their storyboard plans.
 *
 * Not a workaround: `ClipStatus` now carries `duration_s` and `resolution`, so a
 * clip can be priced from the job response alone and the pricing fallback below
 * is only for a mock or server that omits them. What the join is genuinely for is
 * the display fields `ClipStatus` does not have and should not — the beat line,
 * the device family, the ordinal — which belong to the *plan*, not to an attempt's
 * status.
 *
 * @param {{clips?: any[]}} job
 * @param {{route?: any[]}} storyboard
 */
export function joinClipPlans(job, storyboard) {
  const plans = new Map((storyboard?.route ?? []).map((p) => [p.clip_id, p]));
  return (job?.clips ?? []).map((clip) => {
    const plan = plans.get(clip.clip_id) ?? null;
    return {
      ...clip,
      plan,
      // The attempt's own figures win: a clip regenerated at a different
      // resolution is priced by what it actually ran at, not by what was planned.
      duration_s: clip.duration_s ?? plan?.duration_s ?? null,
      resolution: clip.resolution ?? null,
      device_family: plan?.device_family ?? null,
      beat: plan?.beat ?? null,
      ordinal: plan?.ordinal ?? null,
    };
  });
}
