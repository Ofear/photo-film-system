/**
 * The paywall boundary and the gate state machine — the two things that decide
 * what a user can do, and the place AC-M2-06b and AC-M2-12 live in the UI.
 */

import { test, describe } from "node:test";
import assert from "node:assert/strict";
import {
  requiresPayment,
  checkEntitlement,
  explainPaywall,
  gateBApprovalState,
  ENFORCEMENT_POINTS,
  PAYWALL_FREE_OPERATIONS,
  PAYWALL_PAID_OPERATIONS,
} from "../src/domain/paywall.js";
import { applyGate, canTransition, screenForProject, GATE_TRANSITIONS, JOURNEY, PAYWALL_AFTER_SCREEN } from "../src/domain/gates.js";
import { paywallCoverage } from "../src/api/adapter.js";
import { OPERATIONS } from "../src/api/generated/spec.js";

const FUNDED = { settled: 500, available: 500, subscription: { active: true, plan: "studio" } };

describe("free access ends exactly at Gate B (AC-M2-06b)", () => {
  test("every operation up to and including getStoryboard is free", () => {
    for (const op of ["createProject", "addAssets", "deleteAsset", "getCuration", "approveCuration", "getStoryboard"]) {
      assert.equal(requiresPayment(op), false, op);
    }
  });

  test("approveStoryboard, createJob and regenerateClip are the paid three", () => {
    assert.deepEqual(PAYWALL_PAID_OPERATIONS, ["approveStoryboard", "createJob", "regenerateClip"]);
    for (const op of PAYWALL_PAID_OPERATIONS) assert.equal(requiresPayment(op), true, op);
  });

  test("rejecting Gate B is free even though approving it is not (AC-M2-12)", () => {
    assert.equal(requiresPayment("approveStoryboard", { reject: true }), false);
    assert.equal(requiresPayment("approveStoryboard", { reject: false }), true);
    assert.equal(requiresPayment("approveStoryboard"), true);
  });

  test("the free/paid split covers every operation in the contract — none defaults to free", () => {
    const ids = OPERATIONS.map((o: any) => o.operationId);
    const coverage = paywallCoverage(ids);
    assert.deepEqual(coverage.missing, [], "operations with no paywall classification");
    assert.deepEqual(coverage.unknown, [], "classified operations that do not exist");
  });

  test("the paywall is enforced in three places, not one", () => {
    assert.equal(ENFORCEMENT_POINTS.length, 3);
    assert.match(ENFORCEMENT_POINTS[1].check, /pauses instead of failing mid-chain/);
  });

  test("the journey ribbon marks the boundary after Gate B", () => {
    assert.equal(PAYWALL_AFTER_SCREEN, "gate-b");
    const free = JOURNEY.filter((s) => s.free).map((s) => s.screen);
    assert.deepEqual(free, ["upload", "gate-a", "gate-b"]);
  });
});

describe("entitlement — authorised on `available`, never `settled`", () => {
  test("a funded, subscribed account passes", () => {
    assert.deepEqual(checkEntitlement(FUNDED, 200), { ok: true });
  });

  test("no subscription fails even with plenty of credits", () => {
    const d = checkEntitlement({ settled: 900, available: 900, subscription: { active: false } }, 200);
    assert.equal(d.ok, false);
    assert.equal((d as any).reason, "no_subscription");
  });

  test("using `available` is what stops two concurrent jobs overselling (AC-M2-05)", () => {
    // settled is high, but another job holds a reservation, so available is not.
    const credits = { settled: 500, available: 100, subscription: { active: true } };
    const d = checkEntitlement(credits, 200);
    assert.equal(d.ok, false);
    assert.equal((d as any).shortfall_credits, 100);
    // Checking settled instead would have let this through.
    assert.ok(credits.settled >= 200);
  });

  test("the shortfall is exact, so the UI can offer the precise top-up", () => {
    const d = checkEntitlement({ settled: 40, available: 40, subscription: { active: true } }, 246);
    assert.equal((d as any).shortfall_credits, 206);
    assert.equal((d as any).required_credits, 246);
    assert.equal((d as any).available_credits, 40);
  });

  test("missing credit data is treated as zero, not as permission", () => {
    assert.equal(checkEntitlement(undefined as any, 1).ok, false);
    assert.equal(checkEntitlement({}, 1).ok, false);
  });
});

describe("explaining a 402 as a boundary, not an error", () => {
  test("no_subscription offers a plan and says what was free", () => {
    const e = explainPaywall({ reason: "no_subscription", required_credits: 246, available_credits: 900 });
    assert.equal(e.action.kind, "subscribe");
    assert.match(e.detail, /Upload, curation and the storyboard are free/);
  });

  test("insufficient_credits offers the exact shortfall and explains `available`", () => {
    const e = explainPaywall({ reason: "insufficient_credits", required_credits: 246, available_credits: 40, shortfall_credits: 206 });
    assert.equal(e.action.kind, "top_up");
    assert.equal(e.action.credits, 206);
    assert.match(e.title, /206 more credits/);
    assert.match(e.detail, /reserved by another job/);
  });

  test("a shortfall the server omitted is derived rather than shown as zero", () => {
    const e = explainPaywall({ reason: "insufficient_credits", required_credits: 100, available_credits: 30 });
    assert.equal(e.shortfall_credits, 70);
  });
});

describe("the Gate B approve button explains itself before the click", () => {
  const quote = { expected_credits: 200, ceiling_credits: 246 };

  test("funded: approval is enabled and the price line names both figures", () => {
    const s = gateBApprovalState(quote, FUNDED);
    assert.equal(s.can_approve, true);
    assert.match(s.price_line, /Expected 200 credits/);
    assert.match(s.price_line, /ceiling 246 credits/);
    assert.match(s.price_line, /released as each segment finishes/);
  });

  test("it authorises against the CEILING, not the expected spend", () => {
    // Enough for the expectation, short of the ceiling: must still be refused,
    // because a retry would otherwise strand the film mid-chain.
    const s = gateBApprovalState(quote, { settled: 210, available: 210, subscription: { active: true } });
    assert.equal(s.can_approve, false);
    assert.equal(s.paywall?.shortfall_credits, 36);
  });

  test("unfunded: the button is disabled and the reason is the paywall, not a failure", () => {
    const s = gateBApprovalState(quote, { settled: 0, available: 0, subscription: { active: false } });
    assert.equal(s.can_approve, false);
    assert.equal(s.paywall?.reason, "no_subscription");
  });
});

describe("gate transitions (AC-M2-12)", () => {
  test("approving Gate A goes to planning; rejecting returns to ingesting, free", () => {
    assert.deepEqual(applyGate("awaiting_gate_a", "approveGateA").status, "planning");
    const r = applyGate("awaiting_gate_a", "rejectGateA", { reason: "want more candids" });
    assert.equal(r.status, "ingesting");
    assert.equal(r.costs_credits, false);
  });

  test("approving Gate B goes to generating; rejecting returns to planning, free", () => {
    const a = applyGate("awaiting_gate_b", "approveGateB", { retryBudgetPerClip: 2 });
    assert.equal(a.status, "generating");
    assert.equal(a.costs_credits, true);
    assert.equal(a.retry_budget_per_clip, 2);
    const r = applyGate("awaiting_gate_b", "rejectGateB", { reason: "different route" });
    assert.equal(r.status, "planning");
    assert.equal(r.costs_credits, false);
  });

  test("neither rejection costs credits — no reservation exists before Gate B approval", () => {
    for (const action of ["rejectGateA", "rejectGateB", "approveGateA"]) {
      assert.equal(GATE_TRANSITIONS[action].costs_credits, false, action);
    }
    assert.equal(GATE_TRANSITIONS.approveGateB.costs_credits, true);
  });

  test("approving Gate B without an explicit cap is refused, never silently defaulted", () => {
    assert.throws(() => applyGate("awaiting_gate_b", "approveGateB"), /explicitly chosen retry_budget_per_clip/);
  });

  test("a gate cannot be decided from the wrong state", () => {
    assert.throws(() => applyGate("generating", "approveGateB", { retryBudgetPerClip: 2 }), /cannot approveGateB from status "generating"/);
    assert.throws(() => applyGate("awaiting_gate_a", "approveGateB", { retryBudgetPerClip: 2 }), /requires "awaiting_gate_b"/);
    assert.equal(canTransition("awaiting_gate_a", "approveGateB"), false);
    assert.equal(canTransition("awaiting_gate_a", "approveGateA"), true);
  });

  test("an unknown action throws rather than being ignored", () => {
    assert.throws(() => applyGate("awaiting_gate_a", "skipGate"), /unknown gate action/);
  });
});

describe("resuming from a cold load — a gate may be paused for days", () => {
  test("every project status resolves to a screen without any client-side memory", () => {
    assert.deepEqual(screenForProject({ status: "awaiting_gate_a" }), { screen: "gate-a", waiting: false });
    assert.deepEqual(screenForProject({ status: "planning" }), { screen: "gate-b", waiting: true });
    assert.deepEqual(screenForProject({ status: "awaiting_gate_b" }), { screen: "gate-b", waiting: false });
    assert.deepEqual(screenForProject({ status: "generating" }), { screen: "progress", waiting: true });
    assert.deepEqual(screenForProject({ status: "complete" }), { screen: "delivery", waiting: false });
  });

  test("an unknown or missing status falls back to the project list rather than guessing", () => {
    assert.equal(screenForProject({ status: "who_knows" }).screen, "projects");
    assert.equal(screenForProject({}).screen, "projects");
  });
});
