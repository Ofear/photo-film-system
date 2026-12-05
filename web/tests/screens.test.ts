/**
 * The view layer, executed against a minimal DOM shim (`tests/fake-dom.js`).
 *
 * This is not a browser test and does not claim to be one — no layout, no styling,
 * no real events. What it verifies is what can be verified without a browser and
 * matters most: each screen builds without throwing, and the sentences a user has
 * to read before spending money are actually on the page.
 */

import { test, describe, before, after } from "node:test";
import assert from "node:assert/strict";
import { installFakeDom, textOf } from "./fake-dom.js";

let teardown: () => void;
before(() => {
  teardown = installFakeDom();
});
after(() => teardown());

// Imported after the shim is installed only in the sense that these modules do
// not touch `document` at import time; they build nodes when called.
const { gateAScreen } = await import("../src/ui/screens/gate-a.js");
const { gateBScreen } = await import("../src/ui/screens/gate-b.js");
const { progressScreen } = await import("../src/ui/screens/progress.js");
const { deliveryScreen } = await import("../src/ui/screens/delivery.js");
const { billingScreen } = await import("../src/ui/screens/billing.js");
const { uploadScreen } = await import("../src/ui/screens/upload.js");
const { h } = await import("../src/ui/dom.js");
const { buildRoute, buildSegments, buildValidation, buildAssets, buildEscalation, buildRenditions, failingMetrics } = await import("../mock/fixtures.js");

const FUNDED = { settled: 900, available: 900, open_reservations: 0, subscription: { active: true, plan: "studio", monthly_allowance: 600, renews_at: "2026-09-15T00:00:00Z" } };
const route = buildRoute();
const STORYBOARD = {
  route,
  segments: buildSegments(route),
  validation: buildValidation(route),
  quote: { expected_credits: 200, ceiling_credits: 246, currency_estimate: "$90-111" },
};

describe("the DOM helper never lets markup in", () => {
  test("text is set as text, so engine wording renders as characters", () => {
    const el = h("p", { text: "<script>alert(1)</script> & more" });
    assert.equal(el.textContent, "<script>alert(1)</script> & more");
    assert.equal(el.children.length, 0);
  });

  test("passing raw html is refused outright", () => {
    assert.throws(() => h("p", { html: "<b>x</b>" }), /raw html is not settable/);
  });

  test("class and id shorthands, and event binding", () => {
    let clicked = false;
    const el = h("button#go.primary.big", { onclick: () => (clicked = true) });
    assert.equal(el.id, "go");
    assert.ok(el.classList.has("primary") && el.classList.has("big"));
    el.fire("click");
    assert.equal(clicked, true);
  });

  test("null and false children are skipped rather than printed", () => {
    assert.equal(textOf(h("div", null, ["a", null, false, undefined, "b"])), "ab");
  });
});

describe("Gate A screen", () => {
  const draft = { include: new Set<string>(), exclude: new Set<string>(), overrides: {}, rejectReason: "" };
  const props = {
    curation: buildAssets("dairyco-brand"),
    waiting: false,
    draft,
    onDraftChange: () => {},
    onApprove: () => {},
    onReject: () => {},
  };

  test("with no pack chosen it says nothing was left out, rather than looking broken", () => {
    // The default pack excludes nothing, so this is the ORDINARY case now.
    const el = gateAScreen({ ...props, curation: buildAssets("default") } as any);
    const shown = textOf(el);
    assert.match(shown, /left out for quality or near-duplication/);
    assert.match(shown, /No content rule flagged anything/);
    // And it must not imply a step failed or never ran.
    assert.doesNotMatch(shown, /error|failed|unavailable/i);
  });

  test("with no photos left out at all it reads as a finished result", () => {
    const only = buildAssets("default");
    const el = gateAScreen({ ...props, curation: { selected: only.selected, excluded: [] } } as any);
    const shown = textOf(el);
    assert.match(shown, /Nothing was left out\. Every photo you uploaded is in the film\./);
    assert.match(shown, /Curation ran and had no reason to drop anything/);
  });

  test("it renders, and every policy reason appears verbatim", () => {
    const el = gateAScreen(props as any);
    const shown = textOf(el);
    assert.match(shown, /appears to be a memorial ceremony/);
    assert.match(shown, /appears to be a military visit or military content/);
    assert.match(shown, /the tone reads as somber rather than celebratory/);
    assert.match(shown, /appears to be a safety or emergency drill/);
  });

  test("a flag with no reason says so instead of showing a guess", () => {
    const shown = textOf(gateAScreen(props as any));
    assert.match(shown, /sent no explanation/);
    assert.match(shown, /Do not override without checking the photo yourself/);
  });

  test("the screen states that this step is free", () => {
    assert.match(textOf(gateAScreen(props as any)), /Nothing here costs anything/);
  });

  test("an override with no note is complete — approval stays enabled", () => {
    const withOverride = {
      ...props,
      draft: { ...draft, include: new Set(["asset_139"]), overrides: { asset_139: { rule_id: "memorial", justification: "" } } },
    };
    const el = gateAScreen(withOverride as any);
    // The tick is the deliberate act; no prose is demanded before proceeding.
    assert.equal(el.queryAll("button.primary")[0].getAttribute("disabled"), null);
    assert.doesNotMatch(textOf(el), /needs a written justification/);
    assert.match(textOf(el), /1 override will be recorded against your name\./);
    // And the finding's own wording is still on the card next to it.
    assert.match(textOf(el), /appears to be a memorial ceremony/);
  });

  test("the note is optional and off the main path", () => {
    const el = gateAScreen({
      ...props,
      draft: { ...draft, include: new Set(["asset_139"]), overrides: { asset_139: { rule_id: "memorial", justification: "" } } },
    } as any);
    assert.match(textOf(el), /Understood — memorial overridden/);
    assert.match(textOf(el), /Add a note \(optional\)/);
  });

  test("a noted override also enables approval, and the count says how many were noted", () => {
    const el = gateAScreen({
      ...props,
      draft: { ...draft, include: new Set(["asset_139"]), overrides: { asset_139: { rule_id: "memorial", justification: "founders' anniversary" } } },
    } as any);
    assert.equal(el.queryAll("button.primary")[0].getAttribute("disabled"), null);
    assert.match(textOf(el), /1 override will be recorded against your name, 1 with a note\./);
    assert.match(textOf(el), /Note added/);
  });

  test("rejection is offered as free, and needs a reason to be clickable", () => {
    const el = gateAScreen(props as any);
    assert.match(textOf(el), /Reject and re-curate \(free\)/);
    const reject = el.queryAll("button.ghost").at(-1);
    assert.equal(reject.getAttribute("disabled"), "");
  });

  test("the waiting state renders instead of throwing on a null curation", () => {
    assert.match(textOf(gateAScreen({ ...props, curation: null, waiting: true } as any)), /free/);
  });
});

describe("Gate B screen — the highest-value screen", () => {
  const base = {
    storyboard: STORYBOARD,
    credits: FUNDED,
    project: { id: "p1", name: "Film" },
    waiting: false,
    draft: { cap: 2, overrides: {}, rejectReason: "" },
    onDraftChange: () => {},
    onApprove: () => {},
    onReject: () => {},
    onTopUp: () => {},
    onSubscribe: () => {},
  };

  test("it shows every beat, its duration, and its device family", () => {
    const el = gateBScreen(base as any);
    const shown = textOf(el);
    assert.match(shown, /The gate slides open and the morning shift walks in together/);
    assert.match(shown, /The cloth settles and the New Year greeting rests on it/);
    assert.match(shown, /object_occlusion/);
    assert.match(shown, /continuous_travel/);
    // 23 clip rows, in 4 segments.
    assert.equal(el.queryAll("article.clip-row").length, 23);
    assert.equal(el.queryAll("div.segment").length, 4);
  });

  test("every clip's compiled prompt is on the page before anything is sent", () => {
    const prompts = gateBScreen(base as any).queryAll("pre.prompt");
    assert.equal(prompts.length, 23);
    assert.match(textOf(prompts[0]), /Do not hold, do not slow to a stop/);
  });

  test("both cost figures are shown, with the ceiling named as the worst case", () => {
    const shown = textOf(gateBScreen(base as any));
    assert.match(shown, /Expected/);
    assert.match(shown, /Ceiling/);
    assert.match(shown, /246 credits/);
    assert.match(shown, /worst case at your attempt cap/);
  });

  test("the approve button states the amount it will commit", () => {
    const el = gateBScreen(base as any);
    assert.match(textOf(el.query("button.primary")), /Approve and spend up to 246 credits/);
  });

  test("moving the cap changes the amount on the button", () => {
    const el = gateBScreen({ ...base, draft: { ...base.draft, cap: 3 } } as any);
    assert.match(textOf(el.query("button.primary")), /spend up to 369 credits/);
    assert.match(textOf(el), /Recalculated in the browser for a cap of 3/);
  });

  test("all three caps are offered with the consequence of each", () => {
    const el = gateBScreen(base as any);
    assert.equal(el.queryAll("label.cap-option").length, 3);
    assert.match(textOf(el), /cheapest, but a clip that fails once stops for your decision/);
    assert.match(textOf(el), /recommended — matches the measured retry rate/);
  });

  test("V10 and V11's absence is stated on the page, not hidden", () => {
    const shown = textOf(gateBScreen(base as any));
    assert.match(shown, /Not checked yet: V10 and V11/);
    assert.match(shown, /resolved first frame/);
    assert.match(shown, /Gate B cannot promise/);
  });

  test("every finding shows its evidence and a way to acknowledge it", () => {
    const el = gateBScreen(base as any);
    const shown = textOf(el);
    // The measurement — the part with the value in it.
    assert.match(shown, /device family must not repeat within 3 clips/);
    assert.match(shown, /One way to fix it: swap clip_15/);
    // And an Understood button, on every finding without exception.
    const findings = el.queryAll("div.finding");
    assert.ok(findings.length >= 4, `expected several findings, got ${findings.length}`);
    for (const f of findings) {
      const button = f.query("button.ack-button");
      assert.ok(button !== null, `every finding needs an Understood button: ${textOf(f).slice(0, 60)}`);
      assert.equal(textOf(button), "Understood");
    }
    // No text input in the primary path at all.
    assert.equal(el.queryAll("div.finding").filter((f: any) => f.query("label.override") !== null).length, 0);
  });

  test("nothing is acknowledged by default — one click per finding", () => {
    const el = gateBScreen(base as any);
    assert.equal(el.queryAll("div.finding.resolved").length, 0, "nothing pre-clicked");
    assert.equal(el.queryAll("button.ack-button").length, 4, "one button per finding");
    // And no bulk control: a single button clearing a page of findings would make
    // dismissal the easy path, which is the opposite of the point.
    assert.equal(el.queryAll("button.ack-all").length, 0);
  });

  test("pressing Understood records an empty value — no prose required", () => {
    let patched: any = null;
    const el = gateBScreen({ ...base, onDraftChange: (p: any) => (patched = p) } as any);
    // Find the V7 row rather than assuming table order (findings follow clip
    // order, so clip_03's V5 comes first).
    const v7row = el.queryAll("div.finding").find((f: any) => /V7/.test(textOf(f)));
    assert.ok(v7row !== undefined, "expected a V7 finding");
    v7row.query("button.ack-button").fire("click");
    assert.deepEqual(patched, { overrides: { V7: "" } });
  });

  test("an acknowledgement can be undone, so a misclick is not final", () => {
    let patched: any = null;
    const el = gateBScreen({
      ...base,
      draft: { ...base.draft, overrides: { V7: "" } },
      onDraftChange: (p: any) => (patched = p),
    } as any);
    const undo = el.queryAll("button.ghost").find((b: any) => textOf(b) === "Undo");
    assert.ok(undo !== undefined, "an Undo button should be offered");
    undo.fire("click");
    assert.deepEqual(patched, { overrides: {} });
  });

  test("findings are framed as advice, not as permission", () => {
    const shown = textOf(gateBScreen(base as any));
    assert.match(shown, /They are advice, not permission/);
    assert.match(shown, /You decide every one of them/);
    assert.match(shown, /Before you spend/);
    // No refusal language anywhere on the screen.
    for (const word of [/cannot be overridden/i, /not overridable/i, /Only V5/]) {
      assert.doesNotMatch(shown, word, `refusal language: ${word}`);
    }
  });

  test("an acknowledged finding is marked as such rather than hidden", () => {
    const el = gateBScreen({ ...base, draft: { ...base.draft, overrides: { V7: "the repeat is intentional" } } } as any);
    const shown = textOf(el);
    assert.match(shown, /acknowledged/);
    // Still visible with its evidence — acknowledging is not dismissing.
    assert.match(shown, /device family must not repeat within 3 clips/);
    // Two, not one: the fixture has a clip-level V7 and a film-level V7, and the
    // contract keys overrides by rule_id alone (`rule_id -> justification`). So one
    // note acknowledges every finding of that rule. That is the contract's shape,
    // not a UI shortcut — flagged in the report as a thing the user may not expect.
    assert.equal(el.queryAll("div.finding.resolved").length, 2);
    assert.equal(el.queryAll("div.finding").length, 4);
  });

  test("a film-level finding is shown too, labelled as being about the whole film", () => {
    const shown = textOf(gateBScreen(base as any));
    assert.match(shown, /covers 34% of the film/);
    assert.match(shown, /the whole film/);
  });

  test("a serious finding holds approval but always offers the way through", () => {
    const sb = { ...STORYBOARD, validation: [{ rule_id: "V6", severity: "blocking", clip_id: "clip_05", message: "clip_05 action describes speech", overridden: false }] };
    const held = gateBScreen({ ...base, storyboard: sb } as any);
    const shown = textOf(held);
    assert.equal(held.query("section.decision").query("button.primary").getAttribute("disabled"), "");
    assert.match(shown, /press Understood on V6/);
    assert.match(shown, /Nothing here stops you going ahead/);
    assert.doesNotMatch(shown, /cannot be overridden/);

    // One click and approval unlocks — no text at all.
    const cleared = gateBScreen({ ...base, storyboard: sb, draft: { ...base.draft, overrides: { V6: "" } } } as any);
    assert.equal(cleared.query("section.decision").query("button.primary").getAttribute("disabled"), null);
    assert.match(textOf(cleared), /Understood — you have seen this one/);
    // The finding and its evidence are still on the page — acknowledging is not
    // dismissing.
    assert.match(textOf(cleared), /clip_05 action describes speech/);
  });

  test("a blank note DOES unlock approval — it is the Understood answer", () => {
    const sb = { ...STORYBOARD, validation: [{ rule_id: "V6", severity: "blocking", clip_id: "clip_05", message: "x", overridden: false }] };
    const el = gateBScreen({ ...base, storyboard: sb, draft: { ...base.draft, overrides: { V6: "" } } } as any);
    assert.equal(el.query("section.decision").query("button.primary").getAttribute("disabled"), null);
  });

  test("an unfunded account gets the paywall panel with the exact shortfall", () => {
    const el = gateBScreen({ ...base, credits: { settled: 40, available: 40, subscription: { active: true } } } as any);
    // The decision section's own button — the paywall panel has one too (the top-up).
    assert.equal(el.query("section.decision").query("button.primary").getAttribute("disabled"), "");
    const panel = el.query("section.paywall-panel");
    assert.ok(panel !== null, "the paywall panel should be rendered");
    assert.match(textOf(panel), /206 more credits needed/);
    assert.match(textOf(panel), /Top up 206 credits/);
  });

  test("no subscription offers a plan rather than a top-up", () => {
    const el = gateBScreen({ ...base, credits: { settled: 900, available: 900, subscription: { active: false } } } as any);
    assert.match(textOf(el.query("section.paywall-panel")), /Generation needs an active subscription/);
    assert.match(textOf(el.query("section.paywall-panel")), /Choose a plan/);
  });

  test("rejecting is offered as free and needs a reason", () => {
    const el = gateBScreen(base as any);
    assert.match(textOf(el), /Reject and re-plan \(free\)/);
    assert.match(textOf(el), /no credits are reserved until you approve/);
  });

  test("the paywall boundary is drawn into the ribbon", () => {
    assert.match(textOf(gateBScreen(base as any).query("nav.ribbon")), /payment starts/);
  });
});

describe("progress screen", () => {
  const clips = route.map((c, i) => ({
    clip_id: c.clip_id,
    status: i < 20 ? "accepted" : i === 20 ? "escalated" : "queued",
    attempt: i === 20 ? 2 : 1,
    preview_url: i <= 20 ? `/p/${c.clip_id}.mp4` : undefined,
    contact_sheet_url: i <= 20 ? `/cs/${c.clip_id}.jpg` : undefined,
    qc: i === 20 ? { verdict: "escalate", metrics: failingMetrics() } : undefined,
  }));
  const job = {
    id: "job_1",
    status: "paused",
    paused_reason: "awaiting_input",
    retry_budget_per_clip: 2,
    progress: { clips_total: 23, clips_accepted: 20, clips_generating: 2, clips_escalated: 1 },
    spend: { credits_consumed: 110, credits_reserved: 30, ceiling_credits: 246 },
    clips,
  };
  const props = {
    job,
    storyboard: STORYBOARD,
    escalations: [buildEscalation(clips[20].clip_id)],
    credits: FUNDED,
    paywall: null,
    onRegenerate: async () => {},
    onResolveEscalation: async () => {},
    onCancel: () => {},
    onTopUp: () => {},
    onSubscribe: () => {},
    onViewDelivery: () => {},
  };

  test("it renders a tile per clip with the attempt shown against the cap", () => {
    const el = progressScreen(props as any);
    assert.equal(el.queryAll("article.clip-tile").length, 23);
    assert.match(textOf(el), /attempt 2 of 2/);
  });

  test("live spend names the ceiling the user approved", () => {
    const shown = textOf(progressScreen(props as any));
    assert.match(shown, /Spent so far/);
    assert.match(shown, /Ceiling you approved/);
    assert.match(shown, /246 credits/);
  });

  test("the pause is explained as a held place, not a failure", () => {
    assert.match(textOf(progressScreen(props as any)), /No credits are being spent while it waits/);
  });

  test("the escalation shows the verbatim failure, the sheet and the measurements", () => {
    const el = progressScreen(props as any);
    const esc = el.query("article.escalation");
    assert.match(textOf(esc), /the last 2\.7 seconds are frozen/);
    assert.ok(esc.query("img.contact-sheet") !== null);
    assert.match(textOf(esc), /freeze/);
    assert.match(textOf(esc), /9\.4/);
  });

  test("every escalation option carries a price, and two of them are free", () => {
    const options = progressScreen(props as any).queryAll("button.option");
    assert.equal(options.length, 4); // 2 free choices + 2 device suggestions
    assert.equal(progressScreen(props as any).queryAll("button.option.free").length, 2);
    const paid = options.filter((o: any) => !o.classList.has("free"));
    for (const o of paid) assert.match(textOf(o), /\d+ credits/);
  });

  test("a failed metric appears as a number on the tile, never as a mood", () => {
    assert.match(textOf(progressScreen(props as any)), /freeze 2\.7 \(threshold 2\)/);
  });

  test("spending past the ceiling is called out", () => {
    const el = progressScreen({ ...props, job: { ...job, spend: { credits_consumed: 300, credits_reserved: 0, ceiling_credits: 246 } } } as any);
    assert.match(textOf(el), /Spend has passed the ceiling you approved/);
  });
});

describe("the regenerate dialog states the cost before the click", () => {
  test("choosing a priced option opens a dialog whose confirm button is the charge", () => {
    const el = progressScreen({
      job: { id: "j", status: "paused", paused_reason: "awaiting_input", retry_budget_per_clip: 2, progress: { clips_total: 1, clips_accepted: 0, clips_generating: 0, clips_escalated: 1 }, spend: {}, clips: [{ clip_id: "clip_14", status: "escalated", attempt: 2, qc: { verdict: "escalate", metrics: failingMetrics() } }] },
      storyboard: STORYBOARD,
      escalations: [buildEscalation("clip_14")],
      credits: FUNDED,
      paywall: null,
      onRegenerate: async () => {},
      onResolveEscalation: async () => {},
      onCancel: () => {},
      onTopUp: () => {},
      onSubscribe: () => {},
      onViewDelivery: () => {},
    } as any);

    const paidOption = el.queryAll("button.option").find((o: any) => !o.classList.has("free"));
    paidOption.fire("click");

    const host = document.getElementById("dialog-host");
    const dialog = host.query("div.dialog");
    assert.ok(dialog !== null, "a dialog should have opened");
    const shown = textOf(dialog);
    assert.match(shown, /This will charge 8 credits now/);
    assert.match(shown, /taste rather than a defect/);
    assert.match(shown, /Attempts already charged/);
    // The confirm button names the money, not "OK".
    assert.match(textOf(dialog.query("button.primary")), /Spend 8 credits/);
  });

  test("the free resolutions open a dialog that asks for a justification and charges nothing", () => {
    const el = progressScreen({
      job: { id: "j", status: "paused", paused_reason: "awaiting_input", retry_budget_per_clip: 2, progress: { clips_total: 1, clips_accepted: 0, clips_generating: 0, clips_escalated: 1 }, spend: {}, clips: [{ clip_id: "clip_14", status: "escalated", attempt: 2, duration_s: 5, resolution: "768p", qc: { verdict: "escalate", metrics: failingMetrics() } }] },
      storyboard: STORYBOARD,
      escalations: [buildEscalation("clip_14")],
      credits: FUNDED,
      paywall: null,
      onRegenerate: async () => {},
      onResolveEscalation: async () => {},
      onCancel: () => {},
      onTopUp: () => {},
      onSubscribe: () => {},
      onViewDelivery: () => {},
    } as any);

    const freeOption = el.query("button.option.free");
    assert.match(textOf(freeOption), /Ship it as it is/);
    freeOption.fire("click");

    const dialog = document.getElementById("dialog-host").query("div.dialog");
    const shown = textOf(dialog);
    assert.match(shown, /This costs nothing/);
    assert.match(shown, /Why is this acceptable\?/);
    assert.match(shown, /recorded against the QC verdict/);
    assert.match(textOf(dialog.query("button.primary")), /Ship it as it is/);
    document.getElementById("dialog-host").replaceChildren();
  });

  test("confirming a free resolution sends the contract's own enum value", async () => {
    let sent: any = null;
    const el = progressScreen({
      job: { id: "j", status: "paused", paused_reason: "awaiting_input", retry_budget_per_clip: 2, progress: { clips_total: 1, clips_accepted: 0, clips_generating: 0, clips_escalated: 1 }, spend: {}, clips: [{ clip_id: "clip_14", status: "escalated", attempt: 2, duration_s: 5, qc: { verdict: "escalate", metrics: failingMetrics() } }] },
      storyboard: STORYBOARD,
      escalations: [buildEscalation("clip_14")],
      credits: FUNDED,
      paywall: null,
      onRegenerate: async () => {},
      onResolveEscalation: async (clipId: string, body: any) => void (sent = { clipId, body }),
      onCancel: () => {},
      onTopUp: () => {},
      onSubscribe: () => {},
      onViewDelivery: () => {},
    } as any);

    // The second free option is "drop this clip".
    el.queryAll("button.option.free")[1].fire("click");
    const dialog = document.getElementById("dialog-host").query("div.dialog");
    dialog.query("textarea").fire("input", { target: { value: "the film works without it" } });
    await dialog.query("button.primary").listeners.click[0]({});

    assert.deepEqual(sent, { clipId: "clip_14", body: { decision: "drop_clip", justification: "the film works without it" } });
    document.getElementById("dialog-host").replaceChildren();
  });

  test("an unpriced option cannot be confirmed", async () => {
    const { dialog } = await import("../src/ui/components.js");
    const { h: mk } = await import("../src/ui/dom.js");
    dialog({ title: "t", body: [mk("p", { text: "x" })], confirmLabel: "Cost unknown — cannot confirm", confirmDisabled: true, onConfirm: () => {} });
    const host = document.getElementById("dialog-host");
    assert.equal(host.query("div.dialog").query("button.primary").getAttribute("disabled"), "");
    host.replaceChildren();
  });
});

describe("delivery screen", () => {
  test("the editor project is explained as the answer to manual fix-ups", () => {
    const el = deliveryScreen({
      job: { spend: { credits_consumed: 123, credits_reserved: 0, ceiling_credits: 246 } },
      renditions: buildRenditions(),
      onBackToProgress: () => {},
    } as any);
    const shown = textOf(el);
    assert.match(shown, /Editor project/);
    assert.match(shown, /Open it in an editor to change something without regenerating anything/);
    assert.equal(el.queryAll("article.rendition").length, 3);
    assert.match(shown, /Unused and released/);
    assert.match(shown, /123/);
  });

  test("nothing delivered yet renders a plain explanation", () => {
    assert.match(textOf(deliveryScreen({ job: {}, renditions: [], onBackToProgress: () => {} } as any)), /Nothing has been delivered yet/);
  });
});

describe("billing screen", () => {
  const ledger = [
    { id: "l1", ts: "2026-08-19T10:00:00Z", delta_credits: 900, kind: "grant", ref_type: "scenario", ref_id: "happy", balance_after: 900, note: "opening balance" },
    { id: "l2", ts: "2026-08-19T10:01:00Z", delta_credits: -48, kind: "reserve", ref_type: "segment", ref_id: "job:1", balance_after: 852, note: "segment 1 ceiling reserved" },
    { id: "l3", ts: "2026-08-19T10:02:00Z", delta_credits: -5, kind: "consume", ref_type: "clip", ref_id: "clip_01", balance_after: 847, note: "attempt 1 generated" },
  ];

  test("both balances are shown and the difference is explained", () => {
    const shown = textOf(billingScreen({ credits: { ...FUNDED, open_reservations: 48, available: 852 }, ledger, onTopUp: () => {}, onSubscribe: () => {} } as any));
    assert.match(shown, /Available/);
    assert.match(shown, /Settled/);
    assert.match(shown, /Reserved/);
    assert.match(shown, /refused on `available`, never on `settled`/);
    assert.match(shown, /oversell the same credits/);
  });

  test("the pass-through rule and the two absorb cases are disclosed", () => {
    const shown = textOf(billingScreen({ credits: FUNDED, ledger, onTopUp: () => {}, onSubscribe: () => {} } as any));
    assert.match(shown, /Every attempt that produces a video is charged/);
    assert.match(shown, /exactly two cases we absorb/);
    assert.match(shown, /stall race duplicate/);
    assert.match(shown, /crash in submit window/);
  });

  test("the ledger renders every row with its running balance", () => {
    const el = billingScreen({ credits: FUNDED, ledger, onTopUp: () => {}, onSubscribe: () => {} } as any);
    assert.equal(el.query("table.ledger").queryAll("tbody")[0].children.length, 3);
    assert.match(textOf(el), /segment 1 ceiling reserved/);
  });

  test("no subscription is stated plainly, with what still works", () => {
    const shown = textOf(billingScreen({ credits: { settled: 0, available: 0, open_reservations: 0, subscription: { active: false } }, ledger: [], onTopUp: () => {}, onSubscribe: () => {} } as any));
    assert.match(shown, /No active subscription/);
    assert.match(shown, /storyboard still work/);
  });
});

describe("upload screen", () => {
  const draft = { name: "", attested: false, driveFolderId: "", files: [] };
  const props = { project: null, waiting: false, draft, onDraftChange: () => {}, onCreate: () => {}, onUploadFiles: () => {}, onAttachDrive: () => {}, onContinue: () => {} };

  test("the attestation blocks creation until ticked", () => {
    const el = uploadScreen(props as any);
    assert.equal(el.query("button.primary").getAttribute("disabled"), "");
    assert.match(textOf(el), /I hold the rights to these photos/);
    const ready = uploadScreen({ ...props, draft: { ...draft, name: "Film", attested: true } } as any);
    assert.equal(ready.query("button.primary").getAttribute("disabled"), null);
  });

  test("the Drive path says plainly that it does not avoid processing", () => {
    const el = uploadScreen({ ...props, project: { id: "p", name: "F", asset_count: 0 } } as any);
    assert.match(textOf(el), /anchors are cropped and uploaded to the video model either way/);
  });

  test("the free steps are named up front", () => {
    assert.match(textOf(uploadScreen(props as any)), /Nothing is charged until you approve the storyboard/);
  });
});
