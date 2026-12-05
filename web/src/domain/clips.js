/**
 * Per-clip lifecycle and escalation.
 *
 * Escalation is the path where the system stops and asks, and `docs/06 §5.2 ①`
 * is explicit that hitting the cap **never silently continues**. So the UI's job
 * here is to present a decision with its price attached: the contact sheet, the
 * failed metric in plain language, and the credit cost of each option
 * (`openapi.yaml`, listEscalations).
 *
 * The QC verdict vocabulary is the contract's: `pass` | `repair` | `escalate`.
 * A `repair` is an automatic retry — and under attempt-based billing that retry
 * spends the user's money, which is why the attempt counter is shown next to the
 * cap on every clip rather than buried.
 */

import { creditsForGeneration, DRAFT_RESOLUTION } from "./cost.js";

/** From `ClipStatus.status` in `openapi.yaml`. */
export const CLIP_STATES = ["planned", "queued", "generating", "qc", "accepted", "rejected", "escalated"];

/** The free resolutions of an escalation, from `resolveEscalation`'s enum. */
export const ESCALATION_DECISIONS = ["accept_as_is", "drop_clip"];

/**
 * Build a `resolveEscalation` body. `decision` is validated against the contract's
 * enum here so a typo fails in the browser rather than as a 422.
 *
 * @param {"accept_as_is"|"drop_clip"} decision
 * @param {string} [justification]
 */
export function buildEscalationDecision(decision, justification = "") {
  if (!ESCALATION_DECISIONS.includes(decision)) {
    throw new Error(`unknown escalation decision: ${decision} — expected one of ${ESCALATION_DECISIONS.join(", ")}`);
  }
  const body = { decision };
  const reason = justification.trim();
  if (reason !== "") body.justification = reason;
  return body;
}

/** Clip states that are still consuming or about to consume credits. */
export const ACTIVE_CLIP_STATES = ["queued", "generating", "qc"];

/**
 * What happens after a QC verdict, given the approved attempt cap.
 *
 * The cap is the *user's* protection, so it is enforced here in the same terms
 * the user approved it in: attempt N of cap M. A `repair` verdict at the cap
 * escalates instead of retrying.
 *
 * @param {{attempt?: number, status?: string}} clip
 * @param {"pass"|"repair"|"escalate"} verdict
 * @param {number} retryBudgetPerClip
 */
export function nextAfterQc(clip, verdict, retryBudgetPerClip) {
  const attempt = clip?.attempt ?? 1;
  if (verdict === "pass") {
    return { status: "accepted", attempt, will_spend_again: false, reason: "QC passed" };
  }
  if (verdict === "escalate") {
    return {
      status: "escalated",
      attempt,
      will_spend_again: false,
      reason: "QC escalated this clip — it needs a decision before any more credits are spent",
    };
  }
  // repair
  if (attempt >= retryBudgetPerClip) {
    return {
      status: "escalated",
      attempt,
      will_spend_again: false,
      reason: `attempt ${attempt} of ${retryBudgetPerClip} — the cap you approved is reached, so this needs your decision rather than another charge`,
    };
  }
  return {
    status: "queued",
    attempt: attempt + 1,
    will_spend_again: true,
    reason: `retrying as attempt ${attempt + 1} of ${retryBudgetPerClip} — this attempt is charged`,
  };
}

/**
 * The failed metrics of a clip, in the contract's own numbers. Never rounded to
 * "looks bad": `docs/CLAUDE.md` — measure, don't eyeball. A frozen tail looks
 * great in a contact sheet, and a 41%-frozen clip was praised on that basis.
 *
 * @param {{qc?: {verdict?: string, metrics?: any[]}}} clip
 */
export function failedMetrics(clip) {
  return (clip?.qc?.metrics ?? [])
    .filter((m) => m.passed === false)
    .map((m) => ({
      ...m,
      /** e.g. "join 12.4 (threshold 4.0) — blocking" */
      display: `${m.name} ${m.value} (threshold ${m.threshold})${m.severity ? ` — ${m.severity}` : ""}`,
    }));
}

/**
 * An escalation, priced. `explanation` and each option's `description` come from
 * the server verbatim — they are the plain-language halves of the contract
 * (`listEscalations`: "the failed metric in plain language") and paraphrasing
 * them here would put the UI's guess in front of the engine's measurement.
 *
 * @param {{clip_id?: string, contact_sheet_url?: string, explanation?: string, options?: any[]}} escalation
 * @param {{duration_s?: number|null, resolution?: string}} [clipInfo]
 */
export function escalationView(escalation, clipInfo = {}) {
  const duration = clipInfo.duration_s ?? null;
  const resolution = clipInfo.resolution ?? DRAFT_RESOLUTION;

  const options = (escalation?.options ?? []).map((o) => ({
    device_family: o.device_family ?? null,
    description: o.description ?? "",
    credit_cost: o.credit_cost ?? null,
    /** Never invent a price: an unpriced option says so and stays clickable-blocked. */
    cost_line:
      o.credit_cost === undefined || o.credit_cost === null
        ? "Cost not quoted for this option — ask before choosing."
        : `${o.credit_cost} credits`,
    priced: o.credit_cost !== undefined && o.credit_cost !== null,
  }));

  return {
    clip_id: escalation?.clip_id ?? null,
    contact_sheet_url: escalation?.contact_sheet_url ?? null,
    /** Verbatim. e.g. "the last 2.7 seconds are frozen". */
    explanation: escalation?.explanation ?? "",
    options,
    /**
     * The two free resolutions, each a real `resolveEscalation` call.
     *
     * `decision` is the contract's own enum value, so these are options the server
     * accepts rather than labels the UI invented. Both are free because neither
     * generates anything — and before the endpoint existed, the only way to clear
     * an escalation was to pay for another attempt, which made a user pay to say
     * "this is fine". AC-G-04 requires that call to be available: two clips are in
     * the reference film precisely because a human judged their flaws acceptable.
     */
    free_choices: [
      {
        decision: "accept_as_is",
        label: "Ship it as it is",
        credit_cost: 0,
        detail:
          "The clip is already generated and already paid for. Accepting a flaw you can live with costs nothing more, " +
          "and the acceptance is recorded with your name against the QC verdict it overrides.",
        justification_prompt: "Why is this acceptable? (recorded against the QC verdict)",
      },
      {
        decision: "drop_clip",
        label: "Drop this clip from the film",
        credit_cost: 0,
        detail: "The film gets shorter by this beat. Already-spent credits are not refunded, because the clip was generated.",
        justification_prompt: "Why drop it? (recorded)",
      },
    ],
    cheapest_paid_option: options.filter((o) => o.priced).sort((a, b) => a.credit_cost - b.credit_cost)[0] ?? null,
    /** Falls back to duration arithmetic only when the server quoted nothing. */
    estimated_retry_cost:
      duration === null ? null : creditsForGeneration(duration, resolution),
  };
}

/**
 * Progress, as the screen shows it. Derived from `Job.progress` when present and
 * from the clip list otherwise, so a mock or a server that fills only one still
 * renders.
 *
 * @param {{status?: string, paused_reason?: string, progress?: any, clips?: any[]}} job
 */
export function progressView(job) {
  const clips = job?.clips ?? [];
  const count = (s) => clips.filter((c) => c.status === s).length;
  const p = job?.progress ?? {};

  const total = p.clips_total ?? clips.length;
  const accepted = p.clips_accepted ?? count("accepted");
  const escalated = p.clips_escalated ?? count("escalated");
  const generating = p.clips_generating ?? count("generating") + count("queued") + count("qc");

  return {
    status: job?.status ?? "created",
    paused: job?.status === "paused",
    paused_reason: job?.paused_reason ?? null,
    paused_explanation: explainPause(job?.paused_reason),
    clips_total: total,
    clips_accepted: accepted,
    clips_generating: generating,
    clips_escalated: escalated,
    percent_complete: total === 0 ? 0 : Math.round((accepted / total) * 100),
    /** The film cannot finish while these are open — surfaced, not counted away. */
    needs_decision: escalated > 0,
    previews: clips
      .filter((c) => c.preview_url !== undefined && c.preview_url !== null)
      .map((c) => ({ clip_id: c.clip_id, preview_url: c.preview_url, status: c.status, attempt: c.attempt ?? 1 })),
  };
}

/** @param {string|undefined|null} reason */
export function explainPause(reason) {
  switch (reason) {
    case "balance":
      return (
        "Paused on balance, not failed. With chaining, stopping mid-chain would mean the rest of the film " +
        "cannot be generated at all — so the job holds its place and resumes once you top up."
      );
    case "provider_outage":
      return "Paused because the video provider is unavailable. Nothing was charged for the attempts that did not generate.";
    case "awaiting_input":
      return "Paused waiting for your decision on an escalated clip. No credits are being spent while it waits.";
    default:
      return null;
  }
}
