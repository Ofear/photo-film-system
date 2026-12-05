/**
 * Credit arithmetic and the billing decision.
 *
 * These assertions are written against the *numbers in `docs/06 §5`*, not against
 * whatever the code happens to produce, because the figures are measurements
 * from the reference film and the UI's job is to state them accurately before a
 * user spends money.
 */

import { test, describe } from "node:test";
import assert from "node:assert/strict";
import {
  CREDIT_MULTIPLIER,
  PRICE_PER_SECOND_USD,
  RETRY_BUDGET,
  MEASURED_RETRY_FACTOR,
  RAW_2K_COST_RATIO,
  ABSORB_CASES,
  GENERATION_OUTCOMES,
  creditsForGeneration,
  quoteForRoute,
  regenerateCost,
  reservationPlan,
  billingDecision,
  spendView,
  assertCap,
  multiplierFor,
} from "../src/domain/cost.js";

describe("credit unit", () => {
  test("1 credit = 1s of 768P; 2K is the published 1.6 credits/s", () => {
    assert.equal(CREDIT_MULTIPLIER["768p"], 1);
    assert.equal(CREDIT_MULTIPLIER["2k"], 1.6);
  });

  test("the published 1.6 is docs/06's rounding of 1.625 — we bill the published rate", () => {
    // Charging the raw ratio would be ~1.6% above the rate docs/06 §5.1 states.
    assert.equal(RAW_2K_COST_RATIO, 1.625);
    assert.ok(CREDIT_MULTIPLIER["2k"] < RAW_2K_COST_RATIO);
    assert.equal(PRICE_PER_SECOND_USD["2k"], 0.13);
    assert.equal(PRICE_PER_SECOND_USD["768p"], 0.08);
  });

  test("a 5s clip costs 5 credits as a draft and 8 at 2K", () => {
    assert.equal(creditsForGeneration(5, "768p"), 5);
    assert.equal(creditsForGeneration(5, "2k"), 8);
  });

  test("charges round up — a rounded-down charge would absorb a fraction of every attempt", () => {
    assert.equal(creditsForGeneration(3, "2k"), 5); // 4.8
  });

  test("an unknown resolution throws instead of quoting a wrong price", () => {
    assert.throws(() => multiplierFor("4k"), /unknown resolution/);
    assert.throws(() => creditsForGeneration(0, "768p"), /bad duration/);
  });
});

describe("the Gate B quote", () => {
  const route = Array.from({ length: 23 }, (_, i) => ({ clip_id: `clip_${i + 1}`, duration_s: 5 }));

  test("expected uses the measured retry factor; the ceiling uses the approved cap", () => {
    const q = quoteForRoute(route, { retryBudgetPerClip: 2, resolution: "768p" });
    assert.equal(q.first_attempt_credits, 115); // 23 x 5s x 1
    assert.equal(q.ceiling_credits, 230); // cap 2
    // 23 clips x ceil(5 x 1.6) = 23 x 8
    assert.equal(q.expected_credits, 184);
    assert.equal(q.retry_factor, MEASURED_RETRY_FACTOR);
  });

  test("the ceiling scales with the cap, which is why the cap is the user's protection", () => {
    assert.equal(quoteForRoute(route, { retryBudgetPerClip: 1 }).ceiling_credits, 115);
    assert.equal(quoteForRoute(route, { retryBudgetPerClip: 3 }).ceiling_credits, 345);
  });

  test("the expected figure never exceeds the ceiling at the default cap", () => {
    const q = quoteForRoute(route, { retryBudgetPerClip: RETRY_BUDGET.default });
    assert.ok(q.expected_credits <= q.ceiling_credits, `${q.expected_credits} <= ${q.ceiling_credits}`);
  });

  test("a cap of 1 makes expected exceed the ceiling — and that must be visible, not hidden", () => {
    // With one attempt allowed, the retry factor cannot be honoured. The UI has
    // to show a ceiling *below* the expectation rather than quietly clamping it,
    // because clamping would understate the risk of the choice the user is making.
    const q = quoteForRoute(route, { retryBudgetPerClip: 1 });
    assert.ok(q.expected_credits > q.ceiling_credits);
  });

  test("2K costs 1.6x the draft for the same route", () => {
    const draft = quoteForRoute(route, { resolution: "768p", retryBudgetPerClip: 2 });
    const full = quoteForRoute(route, { resolution: "2k", retryBudgetPerClip: 2 });
    assert.equal(full.ceiling_credits, draft.ceiling_credits * 1.6);
  });

  test("per-clip figures carry a hard ceiling of 3x, so one clip cannot drain a project", () => {
    const q = quoteForRoute([{ clip_id: "c1", duration_s: 5 }], { retryBudgetPerClip: 3 });
    assert.equal(q.per_clip[0].hard_ceiling_credits, 15);
  });

  test("the cap is validated at the same bounds openapi.yaml declares", () => {
    assert.throws(() => assertCap(0), /1\.\.3/);
    assert.throws(() => assertCap(4), /1\.\.3/);
    assert.throws(() => assertCap(2.5), /1\.\.3/);
    assert.doesNotThrow(() => assertCap(RETRY_BUDGET.default));
  });
});

describe("reservations", () => {
  test("a segment reserves its ceiling, not its estimate", () => {
    const route = [
      { clip_id: "a", duration_s: 5 },
      { clip_id: "b", duration_s: 5 },
      { clip_id: "c", duration_s: 6 },
    ];
    const quote = quoteForRoute(route, { retryBudgetPerClip: 2, resolution: "768p" });
    const plan = reservationPlan([{ ordinal: 1, clip_ids: ["a", "b"] }, { ordinal: 2, clip_ids: ["c"] }], quote);
    assert.equal(plan[0].reserve_credits, 20); // (5+5) x 2
    assert.equal(plan[1].reserve_credits, 12); // 6 x 2
    // Reserving the estimate instead would stall the film on the first retry.
    assert.ok(plan[0].reserve_credits > plan[0].expected_credits);
  });

  test("a segment naming an unknown clip contributes nothing rather than throwing", () => {
    const quote = quoteForRoute([{ clip_id: "a", duration_s: 5 }], {});
    const plan = reservationPlan([{ ordinal: 1, clip_ids: ["a", "ghost"] }], quote);
    assert.equal(plan[0].reserve_credits, 10);
  });
});

describe("who pays — docs/06 §5.2", () => {
  const gen = { durationS: 5, resolution: "768p" };

  test("the user is charged whenever the vendor charged us", () => {
    for (const outcome of ["qc_accepted", "qc_rejected", "policy_blocked", "user_regenerated", "download_refetch"]) {
      const d = billingDecision(outcome, gen);
      assert.equal(d.user_charged, true, outcome);
      assert.equal(d.credits, 5, outcome);
      assert.equal(d.ledger_row.kind, "consume", outcome);
    }
  });

  test("a QC rejection is charged — that is the risk the user is buying", () => {
    const d = billingDecision("qc_rejected", gen);
    assert.equal(d.credits, 5);
    assert.match(d.explanation, /risk the user is buying/);
  });

  test("nothing the vendor did not bill is charged", () => {
    for (const outcome of ["provider_api_error", "insufficient_balance", "invalid_payload"]) {
      const d = billingDecision(outcome, gen);
      assert.equal(d.vendor_charged, false, outcome);
      assert.equal(d.user_charged, false, outcome);
      assert.equal(d.credits, 0, outcome);
    }
  });

  test("there are exactly TWO absorb cases, and they are the ones the design names", () => {
    assert.deepEqual(ABSORB_CASES.sort(), ["crash_in_submit_window", "stall_race_duplicate"]);
  });

  test("an absorbed case charges nothing but still records a vendor charge as leakage", () => {
    for (const outcome of ABSORB_CASES) {
      const d = billingDecision(outcome, gen);
      assert.equal(d.user_charged, false, outcome);
      assert.equal(d.credits, 0, outcome);
      assert.equal(d.absorbed_credits, 5, outcome);
      // Zero credits, vendor charged: absorbed cost stays visible as margin
      // leakage rather than disappearing (docs/06 §5.2).
      assert.equal(d.ledger_row.delta_credits, 0, outcome);
      assert.equal(d.ledger_row.vendor_charged, true, outcome);
    }
  });

  test("the absorb rule is about OUR failure, not the user's choice", () => {
    // A regeneration the user asked for is charged even though it is a duplicate
    // of an existing clip; the distinction is fault, not duplication.
    assert.equal(billingDecision("user_regenerated", gen).user_charged, true);
    assert.equal(billingDecision("stall_race_duplicate", gen).user_charged, false);
  });

  test("every enumerated outcome states a reason in words a user could read", () => {
    for (const [name, row] of Object.entries(GENERATION_OUTCOMES)) {
      assert.ok(row.note.length > 10, `${name} needs a human-readable note`);
      assert.ok(billingDecision(name, gen).explanation.length > 10, name);
    }
  });

  test("an unknown outcome throws rather than defaulting to free or charged", () => {
    assert.throws(() => billingDecision("mystery", gen), /unknown generation outcome/);
  });
});

describe("regenerate dialog cost", () => {
  test("it is always charged, and the figure is stated before the user commits", () => {
    const c = regenerateCost({ duration_s: 6 }, { resolution: "768p" });
    assert.equal(c.credits, 6);
    assert.equal(c.charged, true);
    assert.match(c.explanation, /costs 6 credits/);
    assert.match(c.explanation, /charged for every attempt/);
  });

  test("2K regeneration is priced at 1.6x", () => {
    assert.equal(regenerateCost({ duration_s: 5 }, { resolution: "2k" }).credits, 8);
  });
});

describe("live spend", () => {
  test("consumed plus reserved is what is out of the balance", () => {
    const v = spendView({ credits_consumed: 60, credits_reserved: 40, ceiling_credits: 200 });
    assert.equal(v.committed, 100);
    assert.equal(v.remaining_to_ceiling, 140);
    assert.equal(v.percent_of_ceiling, 30);
    assert.equal(v.over_ceiling, false);
  });

  test("spending past the disclosed ceiling is flagged, never rounded away", () => {
    assert.equal(spendView({ credits_consumed: 210, ceiling_credits: 200 }).over_ceiling, true);
  });

  test("an empty spend object does not divide by zero", () => {
    assert.equal(spendView().percent_of_ceiling, 0);
  });
});
