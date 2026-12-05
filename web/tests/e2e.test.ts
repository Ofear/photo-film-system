/**
 * End-to-end over real HTTP: the generated client against the mock server.
 *
 * This is the suite that answers the section's definition of done — "the full
 * happy path is exercisable against the mock, plus the escalation and
 * gate-rejection paths" (`docs/08 §3`). Nothing here is stubbed: a socket is
 * opened, the generated client makes the requests, and the mock routes them
 * through the operation table generated from `openapi.yaml`.
 */

import { test, describe, before, after } from "node:test";
import assert from "node:assert/strict";
import type { AddressInfo } from "node:net";
import { createServer } from "../mock/server.js";
import { PfsClient, PaymentRequiredError, ValidationFailedError, ApiError } from "../src/api/generated/client.js";
import { OPERATIONS } from "../src/api/generated/spec.js";
import { quoteForGateB, joinClipPlans } from "../src/api/adapter.js";
import { beatTable, storyboardApprovalState, buildStoryboardDecision } from "../src/domain/storyboard.js";
import { curationView, buildCurationDecision } from "../src/domain/curation.js";
import { gateBApprovalState, explainPaywall } from "../src/domain/paywall.js";
import { escalationView, progressView, failedMetrics, buildEscalationDecision } from "../src/domain/clips.js";
import { regenerateCost } from "../src/domain/cost.js";

/** Boot a mock on an ephemeral port and hand back a client pointed at it. */
async function boot(scenario: string) {
  const { server, world } = createServer({ scenario });
  await new Promise<void>((resolve) => server.listen(0, "127.0.0.1", resolve));
  const { port } = server.address() as AddressInfo;
  const client = new PfsClient({ baseUrl: `http://127.0.0.1:${port}/api/v1`, token: "test-token" });
  return {
    client,
    world,
    close: () => new Promise<void>((resolve) => server.close(() => resolve())),
    /** Poll until the job settles, exactly as the progress screen does. */
    async settle(jobId: string, limit = 400) {
      for (let i = 0; i < limit; i++) {
        const job: any = await client.getJob({ jobId }); // each poll advances the mock
        if (["complete", "paused", "failed", "cancelled"].includes(job.status)) return job;
      }
      throw new Error("job never settled");
    },
  };
}

/** Walk a project from creation to `awaiting_gate_b`. Every step here is free. */
async function toGateB(client: PfsClient) {
  const project: any = await client.createProject({ body: { name: "Rosh Hashana 2026", rights_attested: true } });
  await client.addAssets({ projectId: project.id, body: { drive_folder_id: "drive_folder_abc" } });
  await client.getCuration({ projectId: project.id });
  await client.approveCuration({ projectId: project.id, body: buildCurationDecision({}) });
  const storyboard: any = await client.getStoryboard({ projectId: project.id });
  return { project, storyboard };
}

describe("the happy path, end to end", () => {
  let ctx: Awaited<ReturnType<typeof boot>>;
  before(async () => {
    ctx = await boot("happy");
  });
  after(() => ctx.close());

  test("a project is created only with a rights attestation", async () => {
    await assert.rejects(
      () => ctx.client.createProject({ body: { name: "no attestation", rights_attested: false } }),
      (err: any) => err instanceof ValidationFailedError && /rights_attested is blocking/.test(err.violations[0].message),
    );
  });

  test("upload, Gate A and the storyboard all succeed with no payment involved", async () => {
    const project: any = await ctx.client.createProject({ body: { name: "Film", rights_attested: true } });
    await ctx.client.addAssets({ projectId: project.id, body: { drive_folder_id: "folder" } });

    const curation: any = await ctx.client.getCuration({ projectId: project.id });
    const view = curationView(curation);
    // The DEFAULT policy pack excludes nothing, so nothing is flagged. Photos are
    // only left out for quality or near-duplication.
    assert.ok(view.selected_count > 24);
    assert.equal(view.overridable.length, 0, "nothing to override, because nothing was refused");
    assert.ok(view.excluded_without_policy.length > 0);

    await ctx.client.approveCuration({ projectId: project.id, body: buildCurationDecision({}) });
    const projects: any = await ctx.client.listProjects();
    assert.ok(projects.some((p: any) => p.id === project.id));
  });

  test("Gate B shows the beat table, the segments, the quote and the deferred rules", async () => {
    const { storyboard } = await toGateB(ctx.client);
    const table = beatTable(storyboard);
    assert.equal(table.total_clips, 23);
    assert.equal(table.segments.length, 4);
    assert.deepEqual(table.deferred_rules, ["V10", "V11"]);
    assert.ok(storyboard.quote.expected_credits > 0);
    assert.ok(storyboard.quote.ceiling_credits >= storyboard.quote.expected_credits);
    // Every clip arrives with the prompt that will be sent — a standing rule.
    assert.ok(table.clips.every((c: any) => c.compiled_prompt.length > 0));
  });

  test("Gate B approval, job, generation and delivery complete", async () => {
    const { project, storyboard } = await toGateB(ctx.client);
    const credits: any = await ctx.client.getCredits();
    const quote = quoteForGateB(storyboard, { retryBudgetPerClip: 2 });
    const approval = gateBApprovalState(quote, credits);
    assert.equal(approval.can_approve, true);

    await ctx.client.approveStoryboard({
      projectId: project.id,
      body: buildStoryboardDecision({ retryBudgetPerClip: 2, acceptCeilingCredits: quote.ceiling_credits }),
    });

    const job: any = await ctx.client.createJob({ body: { project_id: project.id, draft: true } });
    assert.equal(job.spend.ceiling_credits, quote.ceiling_credits);

    const final = await ctx.settle(job.id);
    assert.equal(final.status, "complete");
    assert.equal(final.progress.clips_accepted, 23);
    assert.equal(final.progress.clips_escalated, 0);

    // Spend stays inside the ceiling the user agreed to.
    assert.ok(final.spend.credits_consumed <= final.spend.ceiling_credits);

    const renders: any = await ctx.client.listRenders({ jobId: job.id });
    assert.deepEqual(renders.map((r: any) => r.kind).sort(), ["editor_project", "master", "web"]);

    // And the ledger records it, one consume row per generation.
    const ledger: any = await ctx.client.getLedger({ query: { limit: 200 } });
    assert.equal(ledger.filter((r: any) => r.kind === "consume").length, 23);
    assert.equal(ledger.filter((r: any) => r.kind === "reserve").length, 4, "one reservation per segment");
  });

  test("the unused ceiling is released, so the balance folds back correctly", async () => {
    const credits: any = await ctx.client.getCredits();
    assert.equal(credits.open_reservations, 0);
    assert.equal(credits.available, credits.settled - credits.open_reservations);
    assert.ok(credits.available > 0);
  });
});

describe("the paywall — free access ends exactly at Gate B (AC-M2-06b)", () => {
  test("with no subscription every free step works and Gate B approval 402s", async () => {
    const ctx = await boot("no_subscription");
    try {
      const { project, storyboard } = await toGateB(ctx.client);
      // All of that succeeded with no subscription. Now the boundary:
      const quote = quoteForGateB(storyboard, { retryBudgetPerClip: 2 });
      await assert.rejects(
        () =>
          ctx.client.approveStoryboard({
            projectId: project.id,
            body: buildStoryboardDecision({ retryBudgetPerClip: 2, acceptCeilingCredits: quote.ceiling_credits }),
          }),
        (err: any) => {
          assert.ok(err instanceof PaymentRequiredError);
          assert.equal(err.reason, "no_subscription");
          const explained = explainPaywall(err.body as any);
          assert.equal(explained.action.kind, "subscribe");
          return true;
        },
      );
    } finally {
      await ctx.close();
    }
  });

  test("insufficient balance 402s with the exact shortfall, and a top-up clears it", async () => {
    const ctx = await boot("insufficient_credits");
    try {
      const { project, storyboard } = await toGateB(ctx.client);
      const quote = quoteForGateB(storyboard, { retryBudgetPerClip: 2 });
      const body = buildStoryboardDecision({ retryBudgetPerClip: 2, acceptCeilingCredits: quote.ceiling_credits });

      let shortfall = 0;
      await assert.rejects(
        () => ctx.client.approveStoryboard({ projectId: project.id, body }),
        (err: any) => {
          assert.ok(err instanceof PaymentRequiredError);
          assert.equal(err.reason, "insufficient_credits");
          assert.equal(err.shortfallCredits, err.requiredCredits - err.availableCredits);
          shortfall = err.shortfallCredits;
          return true;
        },
      );
      assert.ok(shortfall > 0);

      // The top-up the UI offers is exactly the shortfall — and it is enough.
      ctx.world.topUp(shortfall);
      await ctx.client.approveStoryboard({ projectId: project.id, body });
      const job: any = await ctx.client.createJob({ body: { project_id: project.id } });
      assert.equal(job.status, "generating");
    } finally {
      await ctx.close();
    }
  });

  test("a lower cap can bring an unaffordable film within reach", async () => {
    const ctx = await boot("insufficient_credits");
    try {
      const { project, storyboard } = await toGateB(ctx.client);
      ctx.world.topUp(90); // enough at a cap of 1, not at 2
      const credits: any = await ctx.client.getCredits();

      const atTwo = quoteForGateB(storyboard, { retryBudgetPerClip: 2 });
      const atOne = quoteForGateB(storyboard, { retryBudgetPerClip: 1 });
      assert.equal(gateBApprovalState(atTwo, credits).can_approve, false);
      assert.equal(gateBApprovalState(atOne, credits).can_approve, true);

      await ctx.client.approveStoryboard({
        projectId: project.id,
        body: buildStoryboardDecision({ retryBudgetPerClip: 1, acceptCeilingCredits: atOne.ceiling_credits }),
      });
    } finally {
      await ctx.close();
    }
  });

  test("createJob is the second enforcement point, not a formality", async () => {
    const ctx = await boot("happy");
    try {
      const { project, storyboard } = await toGateB(ctx.client);
      const quote = quoteForGateB(storyboard, { retryBudgetPerClip: 2 });
      await ctx.client.approveStoryboard({
        projectId: project.id,
        body: buildStoryboardDecision({ retryBudgetPerClip: 2, acceptCeilingCredits: quote.ceiling_credits }),
      });
      // Drain the balance between approval and submission.
      ctx.world.credits.settled = 1;
      await assert.rejects(
        () => ctx.client.createJob({ body: { project_id: project.id } }),
        (err: any) => err instanceof PaymentRequiredError && err.reason === "insufficient_credits",
      );
    } finally {
      await ctx.close();
    }
  });
});

describe("gate rejection (AC-M2-12)", () => {
  test("rejecting Gate A returns the project to ingesting and costs nothing", async () => {
    const ctx = await boot("happy");
    try {
      const project: any = await ctx.client.createProject({ body: { name: "F", rights_attested: true } });
      await ctx.client.addAssets({ projectId: project.id, body: { drive_folder_id: "f" } });
      await ctx.client.getCuration({ projectId: project.id });
      const before: any = await ctx.client.getCredits();

      await ctx.client.approveCuration({
        projectId: project.id,
        body: buildCurationDecision({ reject: true, reason: "too many posed group shots, want candids" }),
      });

      const after: any = await ctx.client.getCredits();
      assert.deepEqual({ s: after.settled, r: after.open_reservations }, { s: before.settled, r: before.open_reservations });
      const projects: any = await ctx.client.listProjects();
      assert.equal(projects.find((p: any) => p.id === project.id).status, "ingesting");

      // And it is resumable: curation can be requested again.
      const again: any = await ctx.client.getCuration({ projectId: project.id });
      assert.ok(again.selected.length > 0);
    } finally {
      await ctx.close();
    }
  });

  test("rejecting Gate B returns the project to planning and costs nothing", async () => {
    const ctx = await boot("happy");
    try {
      const { project } = await toGateB(ctx.client);
      const before: any = await ctx.client.getCredits();

      await ctx.client.approveStoryboard({
        projectId: project.id,
        body: buildStoryboardDecision({ reject: true, reason: "want the table earlier in the film" }),
      });

      const after: any = await ctx.client.getCredits();
      assert.equal(after.settled, before.settled);
      assert.equal(after.open_reservations, 0);
      const projects: any = await ctx.client.listProjects();
      assert.equal(projects.find((p: any) => p.id === project.id).status, "planning");

      // Re-planning yields a storyboard again, so the loop is genuinely resumable.
      const storyboard: any = await ctx.client.getStoryboard({ projectId: project.id });
      assert.equal(beatTable(storyboard).total_clips, 23);
    } finally {
      await ctx.close();
    }
  });

  test("a rejection with no reason is refused — re-planning has nothing to act on", async () => {
    const ctx = await boot("happy");
    try {
      const { project } = await toGateB(ctx.client);
      await assert.rejects(
        () => ctx.client.approveStoryboard({ projectId: project.id, body: { reject: true } }),
        (err: any) => err instanceof ValidationFailedError && /requires a reason/.test(err.violations[0].message),
      );
    } finally {
      await ctx.close();
    }
  });

  test("any rule can be overridden with a reason — including the old invariants", async () => {
    const ctx = await boot("happy");
    try {
      const { project, storyboard } = await toGateB(ctx.client);
      const quote = quoteForGateB(storyboard, { retryBudgetPerClip: 2 });
      // V6 (speech) and V1 (light/particle occluder) used to be refused outright.
      await ctx.client.approveStoryboard({
        projectId: project.id,
        body: buildStoryboardDecision({
          retryBudgetPerClip: 2,
          acceptCeilingCredits: quote.ceiling_credits,
          overrides: { V6: "she is singing along, and she agreed to it", V1: "the light wash is the look I want" },
        }),
      });
      const job: any = await ctx.client.createJob({ body: { project_id: project.id } });
      assert.equal(job.status, "generating", "the film proceeds — nothing was refused");
    } finally {
      await ctx.close();
    }
  });

  test("an override with no reason is accepted — an empty value means understood", async () => {
    const ctx = await boot("happy");
    try {
      const { project, storyboard } = await toGateB(ctx.client);
      const quote = quoteForGateB(storyboard, { retryBudgetPerClip: 2 });
      // `gate_b.override_unjustified` no longer exists. This asserted a 422 before.
      await ctx.client.approveStoryboard({
        projectId: project.id,
        body: buildStoryboardDecision({
          retryBudgetPerClip: 2,
          acceptCeilingCredits: quote.ceiling_credits,
          overrides: { V6: "", V1: "" },
        }),
      });
      const job: any = await ctx.client.createJob({ body: { project_id: project.id } });
      assert.equal(job.status, "generating", "acknowledged with no prose, and the film proceeds");
    } finally {
      await ctx.close();
    }
  });

  test("Gate A accepts an override with an empty justification too", async () => {
    const ctx = await boot("happy");
    try {
      const project: any = await ctx.client.createProject({
        body: { name: "Preset pack", rights_attested: true, policy_pack_id: "dairyco-brand" },
      });
      await ctx.client.addAssets({ projectId: project.id, body: { drive_folder_id: "f" } });
      const curation: any = await ctx.client.getCuration({ projectId: project.id });
      const flagged = curation.excluded.find((a: any) => a.policy_flags.length > 0);

      await ctx.client.approveCuration({
        projectId: project.id,
        body: buildCurationDecision({
          includeAssetIds: [flagged.id],
          overrides: [{ asset_id: flagged.id, rule_id: flagged.policy_flags[0].rule_id, justification: "" }],
        }),
      });

      // It moved on: the tick was the whole answer.
      const projects: any = await ctx.client.listProjects();
      assert.equal(projects.find((p: any) => p.id === project.id).status, "planning");
    } finally {
      await ctx.close();
    }
  });

  test("a project that chooses a preset pack does get exclusions, with wording", async () => {
    const ctx = await boot("happy");
    try {
      const project: any = await ctx.client.createProject({
        body: { name: "Kosher dairy brand film", rights_attested: true, policy_pack_id: "dairyco-brand" },
      });
      await ctx.client.addAssets({ projectId: project.id, body: { drive_folder_id: "f" } });
      const curation: any = await ctx.client.getCuration({ projectId: project.id });
      const view = curationView(curation);
      // Presets are offered, never applied by default — this project asked for one.
      assert.ok(view.excluded_count >= 8);
      const memorial = view.excluded.find((a: any) => a.id === "asset_139");
      assert.equal(memorial.flags[0].reason, "appears to be a memorial ceremony");
      assert.ok(view.overridable.length > 0);
    } finally {
      await ctx.close();
    }
  });

  test("a cap outside 1..3 is refused with 422", async () => {
    const ctx = await boot("happy");
    try {
      const { project } = await toGateB(ctx.client);
      await assert.rejects(
        () => ctx.client.approveStoryboard({ projectId: project.id, body: { retry_budget_per_clip: 7 } }),
        (err: any) => err instanceof ValidationFailedError,
      );
    } finally {
      await ctx.close();
    }
  });
});

describe("escalation and paid regeneration", () => {
  test("a clip that hits the cap escalates, and the film waits rather than spending", async () => {
    const ctx = await boot("escalation");
    try {
      const { project, storyboard } = await toGateB(ctx.client);
      const quote = quoteForGateB(storyboard, { retryBudgetPerClip: 2 });
      await ctx.client.approveStoryboard({
        projectId: project.id,
        body: buildStoryboardDecision({ retryBudgetPerClip: 2, acceptCeilingCredits: quote.ceiling_credits }),
      });
      const job: any = await ctx.client.createJob({ body: { project_id: project.id } });
      const settled = await ctx.settle(job.id);

      assert.equal(settled.status, "paused");
      assert.equal(settled.paused_reason, "awaiting_input");
      const progress = progressView(settled);
      assert.equal(progress.needs_decision, true);
      assert.match(progress.paused_explanation, /No credits are being spent/);

      // The escalation carries the sheet, the plain-language failure and prices.
      const escalations: any = await ctx.client.listEscalations({ jobId: job.id });
      assert.equal(escalations.length, 1);
      const joined = joinClipPlans(settled, storyboard);
      const clip = joined.find((c: any) => c.clip_id === escalations[0].clip_id);
      const view = escalationView(escalations[0], { duration_s: clip.duration_s });
      assert.match(view.explanation, /frozen/);
      assert.ok(view.options.every((o: any) => o.priced));
      assert.equal(view.free_choices.length, 2);

      // The clip stopped at exactly the approved cap — never a third charge.
      const escalated = settled.clips.find((c: any) => c.clip_id === escalations[0].clip_id);
      assert.equal(escalated.attempt, 2);
      assert.equal(escalated.qc.verdict, "escalate");

      // Choosing an option is a charged regeneration, priced before the click.
      const cost = regenerateCost({ duration_s: clip.duration_s }, { resolution: "768p" });
      assert.equal(cost.charged, true);
      assert.ok(cost.credits > 0);

      const spendBefore = settled.spend.credits_consumed;
      await ctx.client.regenerateClip({
        jobId: job.id,
        clipId: escalated.clip_id,
        body: { note: "it stops moving at the end", device_family: view.options[0].device_family },
      });
      const done = await ctx.settle(job.id);
      assert.equal(done.status, "complete");
      assert.equal(done.progress.clips_accepted, 23);
      assert.ok(done.spend.credits_consumed > spendBefore, "the regeneration was charged");

      const renders: any = await ctx.client.listRenders({ jobId: job.id });
      assert.equal(renders.length, 3);
    } finally {
      await ctx.close();
    }
  });

  test("a regeneration is refused with 402 when the balance cannot cover it", async () => {
    const ctx = await boot("escalation");
    try {
      const { project, storyboard } = await toGateB(ctx.client);
      const quote = quoteForGateB(storyboard, { retryBudgetPerClip: 2 });
      await ctx.client.approveStoryboard({
        projectId: project.id,
        body: buildStoryboardDecision({ retryBudgetPerClip: 2, acceptCeilingCredits: quote.ceiling_credits }),
      });
      const job: any = await ctx.client.createJob({ body: { project_id: project.id } });
      await ctx.settle(job.id);
      ctx.world.credits.settled = 0;
      ctx.world.credits.open_reservations = 0;
      await assert.rejects(
        () => ctx.client.regenerateClip({ jobId: job.id, clipId: "clip_14", body: { note: "again" } }),
        (err: any) => err instanceof PaymentRequiredError,
      );
    } finally {
      await ctx.close();
    }
  });
});

describe("resolving an escalation for free (AC-M2-15)", () => {
  /** Drive a job to its escalation. */
  async function toEscalation(ctx: Awaited<ReturnType<typeof boot>>) {
    const { project, storyboard } = await toGateB(ctx.client);
    const quote = quoteForGateB(storyboard, { retryBudgetPerClip: 2 });
    await ctx.client.approveStoryboard({
      projectId: project.id,
      body: buildStoryboardDecision({ retryBudgetPerClip: 2, acceptCeilingCredits: quote.ceiling_credits }),
    });
    const job: any = await ctx.client.createJob({ body: { project_id: project.id } });
    const settled = await ctx.settle(job.id);
    const escalations: any = await ctx.client.listEscalations({ jobId: job.id });
    return { project, storyboard, job, settled, escalations };
  }

  test("accept_as_is clears the escalation, finishes the film, and charges nothing", async () => {
    const ctx = await boot("escalation");
    try {
      const { job, settled, escalations } = await toEscalation(ctx);
      assert.equal(settled.paused_reason, "awaiting_input");
      const clipId = escalations[0].clip_id;

      const before: any = await ctx.client.getCredits();
      const spendBefore = settled.spend.credits_consumed;

      await ctx.client.resolveEscalation({
        jobId: job.id,
        clipId,
        body: buildEscalationDecision("accept_as_is", "the hold reads as a deliberate beat here"),
      });

      const done = await ctx.settle(job.id);
      assert.equal(done.status, "complete", "the job un-pauses on resolution");
      assert.equal(done.progress.clips_escalated, 0);
      assert.equal(done.progress.clips_accepted, 23);

      // Free: not one credit moved.
      const after: any = await ctx.client.getCredits();
      assert.equal(after.settled, before.settled, "resolving must not charge");
      assert.equal(done.spend.credits_consumed, spendBefore);

      // The clip is accepted, and the failing measurement is NOT rewritten to a
      // pass — it was accepted despite the verdict, and erasing it would erase why
      // the decision was needed.
      const clip = done.clips.find((c: any) => c.clip_id === clipId);
      assert.equal(clip.status, "accepted");
      assert.equal(clip.qc.verdict, "escalate");
      assert.ok(failedMetrics(clip).length > 0, "the measurements survive the acceptance");

      // And the judgement is on the ledger, with the human's words.
      const ledger: any = await ctx.client.getLedger({ query: { limit: 200 } });
      const row = ledger.find((r: any) => /accept_as_is/.test(r.note ?? ""));
      assert.ok(row !== undefined, "the decision is recorded");
      assert.equal(row.delta_credits, 0);
      assert.match(row.note, /deliberate beat/);

      const renders: any = await ctx.client.listRenders({ jobId: job.id });
      assert.equal(renders.length, 3);
    } finally {
      await ctx.close();
    }
  });

  test("drop_clip finishes the film with that beat removed, also free", async () => {
    const ctx = await boot("escalation");
    try {
      const { job, escalations } = await toEscalation(ctx);
      const clipId = escalations[0].clip_id;
      const before: any = await ctx.client.getCredits();

      await ctx.client.resolveEscalation({
        jobId: job.id,
        clipId,
        body: buildEscalationDecision("drop_clip", "the film works without this moment"),
      });

      const done = await ctx.settle(job.id);
      assert.equal(done.status, "complete", "a dropped clip is settled, not outstanding");
      assert.equal(done.progress.clips_escalated, 0);
      // 22 accepted, not 23 — the film is one beat shorter, and says so.
      assert.equal(done.progress.clips_accepted, 22);
      assert.equal(done.clips.find((c: any) => c.clip_id === clipId).status, "rejected");

      const after: any = await ctx.client.getCredits();
      assert.equal(after.settled, before.settled);
    } finally {
      await ctx.close();
    }
  });

  test("the paid and free paths are genuinely different: regenerating charges, resolving does not", async () => {
    const ctx = await boot("escalation");
    try {
      const { job, escalations } = await toEscalation(ctx);
      const clipId = escalations[0].clip_id;
      const before: any = await ctx.client.getCredits();

      await ctx.client.regenerateClip({ jobId: job.id, clipId, body: { note: "again", device_family: "continuous_travel" } });
      await ctx.settle(job.id);
      const afterPaid: any = await ctx.client.getCredits();
      assert.ok(afterPaid.settled < before.settled, "a regeneration is charged");
    } finally {
      await ctx.close();
    }
  });

  test("resolving a clip that is not escalated is a 409, not a silent success", async () => {
    const ctx = await boot("happy");
    try {
      const { project, storyboard } = await toGateB(ctx.client);
      const quote = quoteForGateB(storyboard, { retryBudgetPerClip: 2 });
      await ctx.client.approveStoryboard({
        projectId: project.id,
        body: buildStoryboardDecision({ retryBudgetPerClip: 2, acceptCeilingCredits: quote.ceiling_credits }),
      });
      const job: any = await ctx.client.createJob({ body: { project_id: project.id } });
      await ctx.settle(job.id);
      await assert.rejects(
        () => ctx.client.resolveEscalation({ jobId: job.id, clipId: "clip_01", body: buildEscalationDecision("accept_as_is") }),
        (err: any) => err instanceof ApiError && err.status === 409,
      );
    } finally {
      await ctx.close();
    }
  });

  test("an invalid decision is refused with 422", async () => {
    const ctx = await boot("escalation");
    try {
      const { job, escalations } = await toEscalation(ctx);
      await assert.rejects(
        () =>
          ctx.client.resolveEscalation({
            jobId: job.id,
            clipId: escalations[0].clip_id,
            body: { decision: "ship_it" } as any,
          }),
        (err: any) => err instanceof ValidationFailedError,
      );
    } finally {
      await ctx.close();
    }
  });
});

describe("a running job is reachable after a reload (AC-M2-16)", () => {
  test("everything the progress screen needs is retrievable from the project alone", async () => {
    const ctx = await boot("escalation");
    try {
      const { project, storyboard } = await toGateB(ctx.client);
      const quote = quoteForGateB(storyboard, { retryBudgetPerClip: 2 });
      await ctx.client.approveStoryboard({
        projectId: project.id,
        body: buildStoryboardDecision({ retryBudgetPerClip: 2, acceptCeilingCredits: quote.ceiling_credits }),
      });
      const started: any = await ctx.client.createJob({ body: { project_id: project.id } });
      await ctx.settle(started.id);

      // Simulate the reload: forget everything except that a project exists. No
      // localStorage, no remembered job id, nothing but the API.
      const projects: any = await ctx.client.listProjects();
      const reloaded = projects.find((p: any) => p.id === project.id);
      assert.equal(reloaded.current_job_id, started.id, "the job id comes from the server");

      const job: any = await ctx.client.getJob({ jobId: reloaded.current_job_id });
      assert.equal(job.id, started.id);
      // Progress, live spend, previews and the open escalation are all reachable.
      assert.equal(job.progress.clips_total, 23);
      assert.ok(job.spend.credits_consumed > 0);
      assert.ok(job.clips.some((c: any) => c.preview_url !== undefined));
      const escalations: any = await ctx.client.listEscalations({ jobId: reloaded.current_job_id });
      assert.equal(escalations.length, 1);

      // And the storyboard still supplies the beat lines the tiles render.
      const sb: any = await ctx.client.getStoryboard({ projectId: project.id });
      const joined = joinClipPlans(job, sb);
      assert.ok(joined.every((c: any) => c.beat !== null));
      // Each clip can be priced from the job response by itself.
      assert.ok(joined.every((c: any) => c.duration_s !== null && c.resolution !== null));
    } finally {
      await ctx.close();
    }
  });

  test("a project with no job running reports no job id, rather than an empty one", async () => {
    const ctx = await boot("happy");
    try {
      const project: any = await ctx.client.createProject({ body: { name: "No job yet", rights_attested: true } });
      const projects: any = await ctx.client.listProjects();
      const found = projects.find((p: any) => p.id === project.id);
      assert.equal(found.current_job_id, undefined, "absent, not null or empty string");
    } finally {
      await ctx.close();
    }
  });
});

describe("the quote states its own basis (AC-M2-13)", () => {
  test("getStoryboard returns the cap, retry factor, resolution and per-clip breakdown", async () => {
    const ctx = await boot("happy");
    try {
      const { storyboard } = await toGateB(ctx.client);
      const quote = storyboard.quote;
      assert.equal(quote.retry_budget_per_clip, 2);
      assert.equal(quote.resolution, "768p");
      assert.ok(quote.retry_factor > 1, "the retry factor folded into expected_credits");
      assert.equal(quote.per_clip.length, 23);
      assert.ok(quote.per_clip.every((c: any) => c.credits_per_attempt > 0 && c.ceiling_credits > 0));

      // At the quoted cap the client shows the server's figures and says so.
      const atQuoted = quoteForGateB(storyboard);
      assert.equal(atQuoted.basis, "server");
      assert.equal(atQuoted.ceiling_credits, quote.ceiling_credits);

      // At another cap it recomputes from the server's own declared basis.
      const atThree = quoteForGateB(storyboard, { retryBudgetPerClip: 3 });
      assert.equal(atThree.basis, "recomputed_locally");
      assert.equal(atThree.retry_factor, quote.retry_factor);
      assert.ok(atThree.ceiling_credits > atQuoted.ceiling_credits);
    } finally {
      await ctx.close();
    }
  });

  test("the ceiling the client shows is the one the server enforces on approval", async () => {
    const ctx = await boot("happy");
    try {
      const { project, storyboard } = await toGateB(ctx.client);
      // Agreeing to less than the real ceiling must be refused, which is only
      // possible because both sides compute the same figure for the same cap.
      const atThree = quoteForGateB(storyboard, { retryBudgetPerClip: 3 });
      await assert.rejects(
        () =>
          ctx.client.approveStoryboard({
            projectId: project.id,
            body: { reject: false, retry_budget_per_clip: 3, accept_ceiling_credits: atThree.ceiling_credits - 1 },
          }),
        (err: any) => err instanceof ValidationFailedError && /ceiling is/.test(err.violations[0].message),
      );
      // The figure the client showed is accepted exactly.
      await ctx.client.approveStoryboard({
        projectId: project.id,
        body: buildStoryboardDecision({ retryBudgetPerClip: 3, acceptCeilingCredits: atThree.ceiling_credits }),
      });
    } finally {
      await ctx.close();
    }
  });
});

describe("pause on balance and resume", () => {
  test("a job that cannot reserve its next segment pauses, then resumes on a top-up", async () => {
    const ctx = await boot("runs_out_midway");
    try {
      const { project, storyboard } = await toGateB(ctx.client);
      const quote = quoteForGateB(storyboard, { retryBudgetPerClip: 2 });
      await ctx.client.approveStoryboard({
        projectId: project.id,
        body: buildStoryboardDecision({ retryBudgetPerClip: 2, acceptCeilingCredits: quote.ceiling_credits }),
      });
      const job: any = await ctx.client.createJob({ body: { project_id: project.id } });

      const paused = await ctx.settle(job.id);
      assert.equal(paused.status, "paused");
      assert.equal(paused.paused_reason, "balance");
      assert.ok(paused.progress.clips_accepted > 0 && paused.progress.clips_accepted < 23, "paused mid-film");
      assert.match(progressView(paused).paused_explanation, /Paused on balance, not failed/);

      // No orphaned reservation, and the balance never goes negative (AC-M1-07).
      const credits: any = await ctx.client.getCredits();
      assert.ok(credits.available >= 0);
      assert.equal(credits.available, credits.settled - credits.open_reservations);

      ctx.world.topUp(400);
      const done = await ctx.settle(job.id);
      assert.equal(done.status, "complete");
      assert.equal(done.progress.clips_accepted, 23);
    } finally {
      await ctx.close();
    }
  });
});

describe("transport and contract conformance", () => {
  let ctx: Awaited<ReturnType<typeof boot>>;
  before(async () => {
    ctx = await boot("happy");
  });
  after(() => ctx.close());

  test("the client exposes a method for every operation in openapi.yaml", () => {
    for (const op of OPERATIONS as any[]) {
      assert.equal(typeof (ctx.client as any)[op.operationId], "function", `missing ${op.operationId}`);
    }
    // 18 since S9 added `editStoryboard` (PUT on the storyboard path) for the
    // storyboard editor. The loop above is the part that matters — this count only
    // stops an operation being added to the contract with no client method and
    // nobody noticing.
    assert.equal(OPERATIONS.length, 18);
    assert.equal(typeof (ctx.client as any).editStoryboard, "function");
  });

  test("a request with no bearer token is refused", async () => {
    const anon = new PfsClient({ baseUrl: ctx.client.baseUrl });
    await assert.rejects(
      () => anon.getCredits(),
      (err: any) => err instanceof ApiError && err.status === 401,
    );
  });

  test("path parameters are substituted and encoded", async () => {
    await assert.rejects(
      () => ctx.client.getJob({ jobId: "does/not exist" }),
      (err: any) => err instanceof ApiError && err.status === 404,
    );
  });

  test("a missing path parameter fails before a request is made", async () => {
    await assert.rejects(() => ctx.client.getJob({} as any), /missing path parameter: jobId/);
  });

  test("query parameters are sent", async () => {
    const ledger: any = await ctx.client.getLedger({ query: { limit: 2 } });
    assert.ok(ledger.length <= 2);
  });

  test("multipart upload is accepted and counted", async () => {
    const project: any = await ctx.client.createProject({ body: { name: "Upload", rights_attested: true } });
    const files = [new File([new Uint8Array([1, 2, 3])], "a.jpg"), new File([new Uint8Array([4, 5])], "b.jpg")];
    await ctx.client.addAssets({ projectId: project.id, files });
    const projects: any = await ctx.client.listProjects();
    assert.equal(projects.find((p: any) => p.id === project.id).asset_count, 2);
  });

  test("an asset can be deleted, which is also the per-person opt-out", async () => {
    const project: any = await ctx.client.createProject({ body: { name: "OptOut", rights_attested: true } });
    await ctx.client.addAssets({ projectId: project.id, body: { drive_folder_id: "f" } });
    await ctx.client.getCuration({ projectId: project.id });
    await ctx.client.deleteAsset({ projectId: project.id, assetId: "asset_003" });
    const curation: any = await ctx.client.getCuration({ projectId: project.id });
    assert.ok(!curation.selected.some((a: any) => a.id === "asset_003"));
  });

  test("a job can be cancelled and its reservations released", async () => {
    const { project, storyboard } = await toGateB(ctx.client);
    const quote = quoteForGateB(storyboard, { retryBudgetPerClip: 2 });
    await ctx.client.approveStoryboard({
      projectId: project.id,
      body: buildStoryboardDecision({ retryBudgetPerClip: 2, acceptCeilingCredits: quote.ceiling_credits }),
    });
    const job: any = await ctx.client.createJob({ body: { project_id: project.id } });
    await ctx.client.getJob({ jobId: job.id });
    await ctx.client.cancelJob({ jobId: job.id });
    const after: any = await ctx.client.getJob({ jobId: job.id });
    assert.equal(after.status, "cancelled");
    const credits: any = await ctx.client.getCredits();
    assert.equal(credits.open_reservations, 0);
  });

  test("an unknown route is a 404 naming the contract, and a wrong method is a 405", async () => {
    const base = ctx.client.baseUrl;
    const notFound = await fetch(`${base}/nope`, { headers: { authorization: "Bearer t" } });
    assert.equal(notFound.status, 404);
    assert.match((await notFound.json()).violations[0].message, /not in openapi\.yaml/);
    const wrongMethod = await fetch(`${base}/credits`, { method: "POST", headers: { authorization: "Bearer t" } });
    assert.equal(wrongMethod.status, 405);
  });

  test("malformed JSON is rejected as 400, not swallowed", async () => {
    const res = await fetch(`${ctx.client.baseUrl}/projects`, {
      method: "POST",
      headers: { authorization: "Bearer t", "content-type": "application/json" },
      body: "{oops",
    });
    assert.equal(res.status, 400);
  });

  test("the mock refuses to serve files outside web/", async () => {
    const res = await fetch(`${ctx.client.baseUrl.replace("/api/v1", "")}/../../etc/passwd`);
    assert.ok([403, 404].includes(res.status), `got ${res.status}`);
  });

  test("the app itself is served, so the mock and the API share an origin", async () => {
    const origin = ctx.client.baseUrl.replace("/api/v1", "");
    const page = await fetch(`${origin}/`);
    assert.equal(page.status, 200);
    assert.match(page.headers.get("content-type") ?? "", /text\/html/);
    const mod = await fetch(`${origin}/src/app.js`);
    assert.equal(mod.status, 200);
    assert.match(mod.headers.get("content-type") ?? "", /javascript/);
  });
});
