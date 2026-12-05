/**
 * The clip lifecycle, the escalation view, and the adapter's presentation helpers.
 *
 * The attempt cap is the user's protection under attempt-based billing, so the
 * tests below are mostly about one question: does the machine ever spend another
 * attempt when the user's approved cap says it must stop and ask?
 */

import { test, describe } from "node:test";
import assert from "node:assert/strict";
import {
  nextAfterQc,
  failedMetrics,
  escalationView,
  progressView,
  explainPause,
  buildEscalationDecision,
  ACTIVE_CLIP_STATES,
  ESCALATION_DECISIONS,
} from "../src/domain/clips.js";
import { quoteForGateB, joinClipPlans } from "../src/api/adapter.js";
import { buildRoute, buildSegments, buildEscalation, failingMetrics } from "../mock/fixtures.js";
import { MEASURED_RETRY_FACTOR } from "../src/domain/cost.js";

describe("the attempt cap decides what happens after QC", () => {
  test("a pass accepts and spends nothing more", () => {
    const n = nextAfterQc({ attempt: 1 }, "pass", 2);
    assert.equal(n.status, "accepted");
    assert.equal(n.will_spend_again, false);
  });

  test("a repair below the cap retries — and says the retry is charged", () => {
    const n = nextAfterQc({ attempt: 1 }, "repair", 2);
    assert.equal(n.status, "queued");
    assert.equal(n.attempt, 2);
    assert.equal(n.will_spend_again, true);
    assert.match(n.reason, /attempt 2 of 2/);
    assert.match(n.reason, /charged/);
  });

  test("a repair AT the cap escalates instead of charging again", () => {
    const n = nextAfterQc({ attempt: 2 }, "repair", 2);
    assert.equal(n.status, "escalated");
    assert.equal(n.will_spend_again, false);
    assert.match(n.reason, /cap you approved is reached/);
  });

  test("a cap of 1 means the very first repair escalates — never a silent second charge", () => {
    assert.equal(nextAfterQc({ attempt: 1 }, "repair", 1).status, "escalated");
    assert.equal(nextAfterQc({ attempt: 1 }, "repair", 1).will_spend_again, false);
  });

  test("an escalate verdict escalates regardless of attempts remaining", () => {
    const n = nextAfterQc({ attempt: 1 }, "escalate", 3);
    assert.equal(n.status, "escalated");
    assert.equal(n.will_spend_again, false);
  });

  test("an attempt counter past the cap still escalates rather than going negative", () => {
    assert.equal(nextAfterQc({ attempt: 9 }, "repair", 2).status, "escalated");
  });
});

describe("failed metrics are reported as numbers, not impressions", () => {
  test("only failures are listed, each with its value and threshold", () => {
    const failed = failedMetrics({ qc: { metrics: failingMetrics() } });
    assert.deepEqual(failed.map((m: any) => m.name).sort(), ["freeze", "mean_motion"]);
    const freeze = failed.find((m: any) => m.name === "freeze");
    assert.equal(freeze.value, 2.7);
    assert.equal(freeze.threshold, 2.0);
    assert.match(freeze.display, /freeze 2\.7 \(threshold 2\)/);
  });

  test("a clip with no QC yet yields nothing rather than throwing", () => {
    assert.deepEqual(failedMetrics({}), []);
  });
});

describe("the escalation view — a decision with its price attached", () => {
  const view = escalationView(buildEscalation("clip_14"), { duration_s: 5, resolution: "768p" });

  test("the explanation is the server's verbatim plain language", () => {
    assert.match(view.explanation, /the last 2\.7 seconds are frozen/);
    assert.match(view.explanation, /9\.4 against a floor of 15\.0/);
  });

  test("every offered option carries a credit cost", () => {
    assert.equal(view.options.length, 2);
    for (const o of view.options) {
      assert.equal(o.priced, true);
      assert.match(o.cost_line, /\d+ credits/);
      assert.ok(o.description.length > 10);
    }
    assert.equal(view.cheapest_paid_option.credit_cost, 8);
  });

  test("an unpriced option says so rather than being shown as free", () => {
    const v = escalationView({ clip_id: "c", options: [{ device_family: "x", description: "y" }] });
    assert.equal(v.options[0].priced, false);
    assert.match(v.options[0].cost_line, /not quoted/);
    assert.equal(v.cheapest_paid_option, null);
  });

  test("the two free resolutions are offered, named by the contract's own enum", () => {
    assert.deepEqual(view.free_choices.map((c: any) => c.decision), ESCALATION_DECISIONS);
    assert.ok(view.free_choices.every((c: any) => c.credit_cost === 0));
    assert.match(view.free_choices[0].detail, /already paid for/);
    // Accepting a rejected clip is a recorded judgement, so it asks for one.
    assert.ok(view.free_choices.every((c: any) => c.justification_prompt.length > 0));
  });

  test("the contact sheet travels with the escalation", () => {
    assert.match(view.contact_sheet_url, /contact-sheet\/clip_14/);
  });
});

describe("resolving an escalation for free (AC-M2-15)", () => {
  test("both decisions build a valid body", () => {
    assert.deepEqual(buildEscalationDecision("accept_as_is"), { decision: "accept_as_is" });
    assert.deepEqual(buildEscalationDecision("drop_clip", "the film works without it"), {
      decision: "drop_clip",
      justification: "the film works without it",
    });
  });

  test("a blank justification is omitted rather than sent as an empty string", () => {
    assert.deepEqual(buildEscalationDecision("accept_as_is", "   "), { decision: "accept_as_is" });
  });

  test("an unknown decision fails in the browser rather than as a 422", () => {
    assert.throws(() => buildEscalationDecision("ship_it" as any), /unknown escalation decision/);
    assert.deepEqual(ESCALATION_DECISIONS, ["accept_as_is", "drop_clip"]);
  });

  test("resolving is free — it is on the free side of the paywall", async () => {
    const { requiresPayment } = await import("../src/domain/paywall.js");
    assert.equal(requiresPayment("resolveEscalation"), false);
    // And regenerating still is not, because that generates a video.
    assert.equal(requiresPayment("regenerateClip"), true);
  });
});

describe("progress and pauses", () => {
  const clips = [
    { clip_id: "a", status: "accepted", attempt: 1, preview_url: "/p/a.mp4" },
    { clip_id: "b", status: "generating", attempt: 2 },
    { clip_id: "c", status: "escalated", attempt: 2, preview_url: "/p/c.mp4" },
    { clip_id: "d", status: "queued", attempt: 0 },
  ];

  test("counts come from the server's progress block when it sends one", () => {
    const v = progressView({ status: "generating", progress: { clips_total: 23, clips_accepted: 10, clips_generating: 2, clips_escalated: 1 }, clips });
    assert.equal(v.clips_total, 23);
    assert.equal(v.clips_accepted, 10);
    assert.equal(v.percent_complete, 43);
  });

  test("counts are derived from the clip list when it does not", () => {
    const v = progressView({ status: "generating", clips });
    assert.equal(v.clips_total, 4);
    assert.equal(v.clips_accepted, 1);
    assert.equal(v.clips_generating, 2); // generating + queued
    assert.equal(v.clips_escalated, 1);
  });

  test("an open escalation is surfaced as needing a decision, not counted away", () => {
    assert.equal(progressView({ clips }).needs_decision, true);
    assert.equal(progressView({ clips: [clips[0]] }).needs_decision, false);
  });

  test("only clips with a preview are offered as previews", () => {
    assert.deepEqual(progressView({ clips }).previews.map((p: any) => p.clip_id), ["a", "c"]);
  });

  test("a pause is explained as a held place, not a failure", () => {
    const v = progressView({ status: "paused", paused_reason: "balance", clips });
    assert.equal(v.paused, true);
    assert.match(v.paused_explanation, /Paused on balance, not failed/);
    assert.match(v.paused_explanation, /resumes once you top up/);
  });

  test("each pause reason has its own words; an unknown one gets none invented", () => {
    assert.match(explainPause("awaiting_input"), /No credits are being spent/);
    assert.match(explainPause("provider_outage"), /Nothing was charged/);
    assert.equal(explainPause("something_new"), null);
    assert.equal(explainPause(undefined), null);
  });

  test("active clip states are the ones that consume or are about to", () => {
    assert.deepEqual(ACTIVE_CLIP_STATES, ["queued", "generating", "qc"]);
  });

  test("an empty job renders as zero rather than dividing by zero", () => {
    assert.equal(progressView({}).percent_complete, 0);
  });
});

describe("adapter — the Gate B quote, now that the contract declares its basis", () => {
  const route = buildRoute();
  /** A quote as the server now sends it: figures plus the basis that produced them. */
  const quote = {
    expected_credits: 200,
    ceiling_credits: 246,
    currency_estimate: "$90-111",
    retry_budget_per_clip: 2,
    retry_factor: 1.6,
    resolution: "768p",
    per_clip: route.map((c) => ({ clip_id: c.clip_id, credits_per_attempt: c.duration_s, ceiling_credits: c.duration_s * 2 })),
  };
  const storyboard = { route, segments: buildSegments(route), quote };

  test("at the quoted cap the server's own figures are used and labelled as such", () => {
    const q = quoteForGateB(storyboard, { retryBudgetPerClip: 2 });
    assert.equal(q.basis, "server");
    assert.equal(q.expected_credits, 200);
    assert.equal(q.ceiling_credits, 246);
    assert.equal(q.currency_estimate, "$90-111");
    assert.match(q.basis_note, /Quoted by the server for an attempt cap of 2/);
    assert.match(q.basis_note, /768P/);
  });

  test("the cap the server quoted is used as the default, not our own guess", () => {
    // No cap passed: it must adopt the server's, not RETRY_BUDGET.default blindly.
    const q = quoteForGateB({ route, quote: { ...quote, retry_budget_per_clip: 3, ceiling_credits: 369 } });
    assert.equal(q.quoted_cap, 3);
    assert.equal(q.basis, "server");
    assert.equal(q.ceiling_credits, 369);
  });

  test("at any other cap the figures are recomputed, using the server's own retry factor", () => {
    const q = quoteForGateB(storyboard, { retryBudgetPerClip: 3 });
    assert.equal(q.basis, "recomputed_locally");
    assert.match(q.basis_note, /Recalculated in the browser for a cap of 3/);
    assert.match(q.basis_note, /server's own retry factor of 1\.6/);
    // 23 clips summing 123s at 768P x cap 3.
    assert.equal(q.ceiling_credits, 123 * 3);
  });

  test("a server retry factor other than the measured default is honoured, not overridden", () => {
    const q = quoteForGateB({ route, quote: { ...quote, retry_factor: 2.2 } }, { retryBudgetPerClip: 3 });
    assert.equal(q.retry_factor, 2.2);
    assert.notEqual(q.retry_factor, MEASURED_RETRY_FACTOR);
    // Recomputation is faithful to the server's basis rather than merely plausible.
    assert.match(q.basis_note, /retry factor of 2\.2/);
  });

  test("a 2K quote is recomputed at 2K, not silently at the draft rate", () => {
    const q = quoteForGateB({ route, quote: { ...quote, resolution: "2k" } }, { retryBudgetPerClip: 3 });
    assert.equal(q.resolution, "2k");
    assert.match(q.basis_note, /2K/);
    assert.ok(q.ceiling_credits > 123 * 3, "2K must cost more than the same route as a draft");
  });

  test("moving the cap moves the ceiling — the reason the basis had to be declared", () => {
    const one = quoteForGateB(storyboard, { retryBudgetPerClip: 1 }).ceiling_credits;
    const three = quoteForGateB(storyboard, { retryBudgetPerClip: 3 }).ceiling_credits;
    assert.equal(three, one * 3);
  });

  test("the server's per-clip breakdown is used, keeping our own hard ceiling guard", () => {
    const q = quoteForGateB(storyboard, { retryBudgetPerClip: 2 });
    assert.equal(q.per_clip.length, 23);
    assert.equal(q.per_clip[0].credits_per_attempt, route[0].duration_s);
    // hard_ceiling_credits is a client-side guard rail the contract does not carry.
    assert.equal(q.per_clip[0].hard_ceiling_credits, route[0].duration_s * 3);
  });

  test("a storyboard with no server quote still produces a usable local one", () => {
    const q = quoteForGateB({ route }, { retryBudgetPerClip: 2 });
    assert.equal(q.basis, "recomputed_locally");
    assert.ok(q.ceiling_credits > 0);
    assert.equal(q.currency_estimate, null);
  });
});

describe("adapter — joining clip plans for their display fields", () => {
  const route = buildRoute();

  test("a job clip gains the beat, device and ordinal that live on the plan", () => {
    const joined = joinClipPlans({ clips: [{ clip_id: "clip_02", status: "accepted", duration_s: 5, resolution: "768p" }] }, { route });
    assert.equal(joined[0].device_family, "object_occlusion");
    assert.ok(joined[0].beat.length > 0);
    assert.equal(joined[0].ordinal, 2);
  });

  test("the attempt's own duration and resolution win over the plan's", () => {
    // A clip regenerated at 2K is priced by what it actually ran at.
    const joined = joinClipPlans({ clips: [{ clip_id: "clip_02", status: "accepted", duration_s: 6, resolution: "2k" }] }, { route });
    assert.equal(joined[0].duration_s, 6, "not the plan's 5");
    assert.equal(joined[0].resolution, "2k");
  });

  test("the plan is still a fallback for a server that omits the duration", () => {
    const joined = joinClipPlans({ clips: [{ clip_id: "clip_02", status: "accepted" }] }, { route });
    assert.equal(joined[0].duration_s, 5);
    assert.equal(joined[0].resolution, null);
  });

  test("a clip with no matching plan is null-filled, not silently dropped", () => {
    const joined = joinClipPlans({ clips: [{ clip_id: "ghost", status: "queued" }] }, { route });
    assert.equal(joined.length, 1);
    assert.equal(joined[0].duration_s, null);
    assert.equal(joined[0].plan, null);
  });

  test("a missing storyboard does not throw", () => {
    assert.deepEqual(joinClipPlans({ clips: [] }, undefined), []);
    assert.equal(joinClipPlans({ clips: [{ clip_id: "a" }] }, null).length, 1);
  });
});

describe("the localStorage job map is gone", () => {
  test("adapter.js no longer exports jobIndex — the job comes from Project.current_job_id", async () => {
    const adapter: any = await import("../src/api/adapter.js");
    assert.equal(adapter.jobIndex, undefined, "jobIndex should have been deleted, not left dormant");
  });

  test("only two presentation helpers remain, and neither is a contract workaround", async () => {
    const adapter: any = await import("../src/api/adapter.js");
    const helpers = Object.keys(adapter).filter((k) => typeof adapter[k] === "function");
    assert.deepEqual(helpers.sort(), ["joinClipPlans", "paywallCoverage", "quoteForGateB"]);
  });
});
