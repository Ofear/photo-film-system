/**
 * Credit arithmetic and the billing decision, per `docs/06 §5`.
 *
 * This module exists so no screen ever computes money inline. It is pure and
 * synchronous: given a route and a cap it says what the user is agreeing to,
 * and given a generation outcome it says who pays. Both answers appear in the
 * UI as text the user reads *before* committing.
 *
 * The one rule everything here derives from (`docs/06 §5.2`):
 *
 *     billable  <=>  the provider billed us for this generation
 *
 * with a single generalised exception: **we absorb whenever OUR failure, not
 * the user's choice, may have caused a duplicate charge.** There are exactly
 * two such cases; they are enumerated in ABSORB_CASES below and nowhere else.
 */

/** Vendor list price per generated second (`docs/06 §5.1`). */
export const PRICE_PER_SECOND_USD = { "768p": 0.08, "2k": 0.13 };

/**
 * Credit multipliers. 1 credit = 1s of 768P generation.
 *
 * `docs/06 §5.1` writes the 2K rate as **1.6 credits/second**, derived from
 * $0.13 ÷ $0.08. That division is actually **1.625** — the doc rounds it, and the
 * rounded figure is the *decided published rate*, not an approximation of a
 * truer one. So the rate is stated here and the raw ratio is kept beside it:
 * quoting 1.625 would charge users ~1.6% above the rate we publish, which is a
 * pricing change disguised as a refactor.
 *
 * @type {Record<string, number>}
 */
export const CREDIT_MULTIPLIER = { "768p": 1, "2k": 1.6 };

/**
 * The unrounded vendor cost ratio. Ours to watch, not the user's to pay: if this
 * drifts far from `CREDIT_MULTIPLIER["2k"]`, the published rate needs revisiting
 * in `docs/06 §5.1` — it does not get silently recomputed here.
 */
export const RAW_2K_COST_RATIO = PRICE_PER_SECOND_USD["2k"] / PRICE_PER_SECOND_USD["768p"];

/** A draft pass is 768P — the default flow, because attempts cost the user. */
export const DRAFT_RESOLUTION = "768p";
export const FINAL_RESOLUTION = "2k";

/** Attempt cap bounds, from `openapi.yaml` (`retry_budget_per_clip`). */
export const RETRY_BUDGET = { min: 1, max: 3, default: 2 };

/**
 * Measured retry factor from the reference film: ~35 generations for 23 shipped
 * clips (`docs/06 §1`). Used for the *expected* quote only — never the ceiling.
 */
export const MEASURED_RETRY_FACTOR = 1.6;

/** Per-clip hard ceiling, so one pathological clip cannot drain a project. */
export const PER_CLIP_CEILING_MULTIPLE = 3;

/** @param {string} resolution */
export function multiplierFor(resolution) {
  const m = CREDIT_MULTIPLIER[String(resolution).toLowerCase()];
  if (m === undefined) throw new Error(`unknown resolution: ${resolution}`);
  return m;
}

/**
 * Credits for one generation. Rounded **up**: a ledger row is an integer and
 * rounding a charge down would mean absorbing a fraction of every attempt.
 * @param {number} durationS @param {string} resolution
 */
export function creditsForGeneration(durationS, resolution) {
  if (!Number.isFinite(durationS) || durationS <= 0) throw new Error(`bad duration: ${durationS}`);
  return Math.ceil(durationS * multiplierFor(resolution));
}

/**
 * The Gate B quote. Returns both figures the user must see before approving:
 * the expected spend at the measured retry factor, and the hard ceiling at the
 * attempt cap they are about to approve.
 *
 * `docs/06 §5.2 ①`: attempts must be pre-disclosed and capped, never silently
 * spent — pre-disclosure is the user's only protection under pass-through.
 *
 * @param {{duration_s?: number}[]} route
 * @param {{resolution?: string, retryBudgetPerClip?: number, retryFactor?: number}} [opts]
 */
export function quoteForRoute(route, opts = {}) {
  const resolution = opts.resolution ?? DRAFT_RESOLUTION;
  const cap = opts.retryBudgetPerClip ?? RETRY_BUDGET.default;
  const retryFactor = opts.retryFactor ?? MEASURED_RETRY_FACTOR;
  assertCap(cap);

  const perClip = route.map((clip) => {
    const duration = clip.duration_s ?? 0;
    const once = duration === 0 ? 0 : creditsForGeneration(duration, resolution);
    return {
      clip_id: clip.clip_id,
      duration_s: duration,
      credits_per_attempt: once,
      expected_credits: Math.ceil(once * retryFactor),
      ceiling_credits: once * cap,
      /** A repair loop cannot exceed this, whatever the cap says. */
      hard_ceiling_credits: once * PER_CLIP_CEILING_MULTIPLE,
    };
  });

  const sum = (key) => perClip.reduce((t, c) => t + c[key], 0);
  return {
    resolution,
    retry_budget_per_clip: cap,
    retry_factor: retryFactor,
    clips_total: route.length,
    generated_seconds_expected: Math.ceil(route.reduce((t, c) => t + (c.duration_s ?? 0), 0) * retryFactor),
    first_attempt_credits: sum("credits_per_attempt"),
    expected_credits: sum("expected_credits"),
    ceiling_credits: sum("ceiling_credits"),
    per_clip: perClip,
  };
}

/** @param {number} cap */
export function assertCap(cap) {
  if (!Number.isInteger(cap) || cap < RETRY_BUDGET.min || cap > RETRY_BUDGET.max) {
    throw new Error(`retry_budget_per_clip must be an integer in ${RETRY_BUDGET.min}..${RETRY_BUDGET.max}, got ${cap}`);
  }
}

/**
 * Cost of one user-requested regeneration. This is *taste, not a defect*
 * (`openapi.yaml`, regenerateClip) so it is always charged, and the dialog must
 * state the figure before the user commits.
 *
 * @param {{duration_s?: number}} clip
 * @param {{resolution?: string}} [opts]
 */
export function regenerateCost(clip, opts = {}) {
  const resolution = opts.resolution ?? DRAFT_RESOLUTION;
  const credits = creditsForGeneration(clip.duration_s ?? 0, resolution);
  return {
    credits,
    resolution,
    charged: true,
    /** Rendered verbatim in the dialog. */
    explanation:
      `This regeneration costs ${credits} credits (${clip.duration_s ?? 0}s at ${resolution.toUpperCase()}). ` +
      "You are charged for every attempt, including one you then reject — a regeneration you " +
      "asked for is charged even if you prefer the original.",
  };
}

/**
 * Reserve to the **ceiling**, not the estimate (`docs/06 §5.3`): a user holding
 * exactly the expected balance would otherwise stall mid-film on the first
 * retry, and with chaining a mid-chain stop means the rest of the film cannot
 * be generated at all.
 *
 * @param {{clip_ids?: string[]}[]} segments
 * @param {ReturnType<typeof quoteForRoute>} quote
 */
export function reservationPlan(segments, quote) {
  const byClip = new Map(quote.per_clip.map((c) => [c.clip_id, c]));
  return segments.map((seg) => {
    const clips = (seg.clip_ids ?? []).map((id) => byClip.get(id)).filter((c) => c !== undefined);
    return {
      ordinal: seg.ordinal,
      clip_ids: seg.clip_ids ?? [],
      reserve_credits: clips.reduce((t, c) => t + c.ceiling_credits, 0),
      expected_credits: clips.reduce((t, c) => t + c.expected_credits, 0),
    };
  });
}

// ---------------------------------------------------------------------------
// Who pays for this generation
// ---------------------------------------------------------------------------

/**
 * The outcomes table of `docs/06 §5.2`, as data. `vendor_charged` is the whole
 * predicate; `absorbed` is the two-case exception.
 *
 * @type {Record<string, {vendor_charged: boolean|"unverified", absorbed: boolean, note: string}>}
 */
export const GENERATION_OUTCOMES = {
  qc_accepted: { vendor_charged: true, absorbed: false, note: "generated and accepted by QC — this clip is in your film" },
  qc_rejected: {
    vendor_charged: true,
    absorbed: false,
    note: "a video was produced; this is the risk the user is buying",
  },
  policy_blocked: {
    vendor_charged: true,
    absorbed: false,
    note: "blocked by a content rule after generation",
    /**
     * **No longer reachable.** This was the one row where a user paid for a
     * generation they could never receive — and the reason it existed was output
     * verification refusing to deliver a finished clip. Nothing blocks delivery
     * now: `PlatformInvariants` is down to two record-keeping flags, and policy is
     * advisory (`src/pfs_contracts/domain/policy.py`).
     *
     * The row stays because the billing *rule* has not changed and this is still
     * the correct answer if a tenant ever opts into a blocking pack. It is marked
     * so the billing screen can show it as inapplicable rather than as a live
     * risk, which would be the same overstatement in the other direction.
     */
    reachable: false,
    unreachable_note: "nothing blocks delivery today — kept because the billing rule is unchanged if a tenant ever opts in",
  },
  user_regenerated: { vendor_charged: true, absorbed: false, note: "taste — the user asked for it" },
  provider_api_error: { vendor_charged: false, absorbed: false, note: "nothing generated, nothing charged" },
  insufficient_balance: { vendor_charged: false, absorbed: false, note: "402 — nothing is charged on 402" },
  invalid_payload: { vendor_charged: false, absorbed: false, note: "rejected before generating — our compiler bug" },
  download_refetch: { vendor_charged: true, absorbed: false, note: "charged once; re-fetching costs nothing extra" },
  stall_race_duplicate: {
    vendor_charged: true,
    absorbed: true,
    note: "resubmitted an uncancellable running task — our stall race, so we absorb the duplicate",
  },
  crash_in_submit_window: {
    vendor_charged: true,
    absorbed: true,
    note: "crashed after persisting intent, before the provider call returned — we cannot know if it was accepted, so we absorb",
  },
};

/**
 * The two absorb cases, named. If a third ever appears it belongs here and in
 * `docs/06 §5.2`, not scattered through the UI.
 */
export const ABSORB_CASES = Object.keys(GENERATION_OUTCOMES).filter((k) => GENERATION_OUTCOMES[k].absorbed);

/**
 * Who pays, and what the ledger row looks like.
 *
 * Absorbed cases still write a row (`delta_credits: 0`, `vendor_charged: true`)
 * so absorbed cost stays visible as margin leakage instead of disappearing
 * (`docs/06 §5.2`). Non-billable outcomes write a zero-credit row too, so
 * attempt counts and pass rates stay measurable (AC-M1-09).
 *
 * @param {string} outcome one of GENERATION_OUTCOMES
 * @param {{durationS: number, resolution?: string}} generation
 */
export function billingDecision(outcome, generation) {
  const row = GENERATION_OUTCOMES[outcome];
  if (row === undefined) throw new Error(`unknown generation outcome: ${outcome}`);
  const resolution = generation.resolution ?? DRAFT_RESOLUTION;
  const full = creditsForGeneration(generation.durationS, resolution);
  const userCharged = row.vendor_charged === true && !row.absorbed;

  return {
    outcome,
    vendor_charged: row.vendor_charged,
    absorbed: row.absorbed,
    user_charged: userCharged,
    credits: userCharged ? full : 0,
    /** What the film's cost *would* have been — the leakage figure. */
    absorbed_credits: row.absorbed ? full : 0,
    ledger_row: {
      kind: userCharged ? "consume" : "adjustment",
      delta_credits: userCharged ? -full : 0,
      vendor_charged: row.vendor_charged === true,
      note: row.note,
    },
    explanation: userCharged
      ? `Charged ${full} credits — ${row.note}.`
      : `Not charged — ${row.note}.`,
  };
}

/**
 * Live spend for the progress screen. `credits_reserved` is the open
 * reservation, so consumed + reserved is what is currently out of the balance.
 * @param {{credits_consumed?: number, credits_reserved?: number, ceiling_credits?: number}} spend
 */
export function spendView(spend = {}) {
  const consumed = spend.credits_consumed ?? 0;
  const reserved = spend.credits_reserved ?? 0;
  const ceiling = spend.ceiling_credits ?? 0;
  const committed = consumed + reserved;
  return {
    consumed,
    reserved,
    ceiling,
    committed,
    remaining_to_ceiling: Math.max(0, ceiling - consumed),
    percent_of_ceiling: ceiling === 0 ? 0 : Math.min(100, Math.round((consumed / ceiling) * 100)),
    /** True once the film has spent more than its disclosed ceiling. Should never happen. */
    over_ceiling: ceiling > 0 && consumed > ceiling,
  };
}
