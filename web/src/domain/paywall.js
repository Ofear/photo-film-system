/**
 * The paywall, as a designed product boundary rather than an error state.
 *
 * `docs/06 §5.0`: generation is a paid action. A user may upload, get curation,
 * and see the storyboard/beat table for free — that costs us only VLM calls and
 * is a genuinely useful preview — but **the first video second requires
 * payment**. Free access ends *exactly* at Gate B approval (AC-M2-06b).
 *
 * The UI consequence, which is the whole reason this module is separate: the
 * screens up to Gate B must never show a locked state, and Gate B approval must
 * show the price and the exact shortfall *before* the user clicks. A 402 that
 * surprises the user means the boundary was drawn in the wrong place.
 */

import { PAYWALL_FREE_OPERATIONS, PAYWALL_PAID_OPERATIONS } from "../api/adapter.js";

export { PAYWALL_FREE_OPERATIONS, PAYWALL_PAID_OPERATIONS };

/** The three enforcement points of `docs/06 §5.0`, for display on the billing screen. */
export const ENFORCEMENT_POINTS = [
  {
    where: "API — Gate B approval and job submission",
    check: "active subscription and available balance >= the whole film's estimate, else 402 with the shortfall",
  },
  {
    where: "Orchestrator — per segment",
    check: "hard reservation of the segment's ceiling before its first clip is submitted; a job that cannot reserve pauses instead of failing mid-chain",
  },
  {
    where: "Model adapter — per generation",
    check: "final balance assertion immediately before submit — the last defence against a concurrency race overselling credits",
  },
];

/**
 * Is this operation free? Rejecting a gate is free even though approving Gate B
 * is not: a rejection creates no reservation, so there is nothing to charge
 * (AC-M2-12).
 *
 * @param {string} operationId
 * @param {{reject?: boolean}} [body]
 */
export function requiresPayment(operationId, body = {}) {
  if (!PAYWALL_PAID_OPERATIONS.includes(operationId)) return false;
  if (operationId === "approveStoryboard" && body.reject === true) return false;
  return true;
}

/**
 * The authorisation decision. Uses `available`, never `settled`: `settled` lets
 * two concurrent jobs both pass the check and oversell (`openapi.yaml`,
 * getCredits; AC-M2-05).
 *
 * @param {{available?: number, settled?: number, subscription?: {active?: boolean, plan?: string}}} credits
 * @param {number} requiredCredits
 * @returns {{ok: true} | {ok: false, reason: "no_subscription"|"insufficient_credits", required_credits: number, available_credits: number, shortfall_credits: number}}
 */
export function checkEntitlement(credits, requiredCredits) {
  const available = credits?.available ?? 0;
  const active = credits?.subscription?.active === true;
  if (!active) {
    return {
      ok: false,
      reason: "no_subscription",
      required_credits: requiredCredits,
      available_credits: available,
      shortfall_credits: Math.max(0, requiredCredits - available),
    };
  }
  if (available < requiredCredits) {
    return {
      ok: false,
      reason: "insufficient_credits",
      required_credits: requiredCredits,
      available_credits: available,
      shortfall_credits: requiredCredits - available,
    };
  }
  return { ok: true };
}

/**
 * Turn a 402 body (or a local `checkEntitlement` failure — they are the same
 * shape on purpose) into the words and the call to action a screen shows.
 *
 * @param {{reason?: string, required_credits?: number, available_credits?: number, shortfall_credits?: number}} body
 */
export function explainPaywall(body = {}) {
  const required = body.required_credits ?? 0;
  const available = body.available_credits ?? 0;
  const shortfall = body.shortfall_credits ?? Math.max(0, required - available);
  if (body.reason === "no_subscription") {
    return {
      reason: "no_subscription",
      title: "Generation needs an active subscription",
      detail:
        "Upload, curation and the storyboard are free — you have seen the whole film on paper. " +
        "The first generated second is the paid step.",
      action: { kind: "subscribe", label: "Choose a plan", credits: required },
      shortfall_credits: shortfall,
      required_credits: required,
      available_credits: available,
    };
  }
  return {
    reason: "insufficient_credits",
    title: `${shortfall} more credits needed`,
    detail:
      `This film needs ${required} credits at the attempt cap you approved and you have ${available} available. ` +
      "Available excludes credits already reserved by another job, which is why it can be lower than your settled balance.",
    action: { kind: "top_up", label: `Top up ${shortfall} credits`, credits: shortfall },
    shortfall_credits: shortfall,
    required_credits: required,
    available_credits: available,
  };
}

/**
 * Should the Gate B approve button be enabled, and what does the price line say?
 * Called on render, so the user sees the outcome before committing rather than
 * discovering it in a 402.
 *
 * @param {{ceiling_credits: number, expected_credits: number}} quote
 * @param {Parameters<typeof checkEntitlement>[0]} credits
 */
export function gateBApprovalState(quote, credits) {
  const decision = checkEntitlement(credits, quote.ceiling_credits);
  if (decision.ok) {
    return {
      can_approve: true,
      paywall: null,
      price_line:
        `Expected ${quote.expected_credits} credits · ceiling ${quote.ceiling_credits} credits at your attempt cap. ` +
        "The ceiling is reserved when you approve; the unused remainder is released as each segment finishes.",
    };
  }
  const explained = explainPaywall(decision);
  return {
    can_approve: false,
    paywall: explained,
    price_line: `Ceiling ${quote.ceiling_credits} credits — ${explained.title}.`,
  };
}
