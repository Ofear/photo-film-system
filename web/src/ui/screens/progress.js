/**
 * Generation progress, per-clip previews, escalations, and the regenerate dialog.
 *
 * Two product facts drive the layout:
 *
 *  - **Live spend is visible per clip** (`docs/06 §5.2 ①`). Every auto-retry is
 *    spending the user's money, so the attempt counter sits next to the cap on
 *    every clip rather than being buried in a log.
 *  - **An escalation is a decision, not an error.** It carries the contact sheet,
 *    the failed metric as a number, and the price of each way out — and the two
 *    free ways out are offered as prominently as the paid ones.
 */

import { h, append, pill, disclosure, definitions } from "../dom.js";
import { screen, ribbon, metricTable, dialog, severityKind, paywallPanel } from "../components.js";
import { progressView, escalationView, failedMetrics, buildEscalationDecision } from "../../domain/clips.js";
import { joinClipPlans } from "../../api/adapter.js";
import { spendView, regenerateCost } from "../../domain/cost.js";

/**
 * @param {{
 *   job: any, storyboard: any, escalations: any[], credits: any, paywall: any,
 *   onRegenerate: (clipId: string, body: any) => Promise<void>,
 *   onCancel: () => void, onTopUp: (c: number) => void, onSubscribe: () => void,
 *   onViewDelivery: () => void,
 * }} props
 */
export function progressScreen(props) {
  const { job, storyboard, escalations } = props;
  const progress = progressView(job);
  const spend = spendView(job.spend);
  const clips = joinClipPlans(job, storyboard);
  const cap = storyboard?.retry_budget_per_clip ?? job.retry_budget_per_clip ?? null;

  const el = screen(
    "Generation",
    `${progress.clips_accepted} of ${progress.clips_total} clips accepted.`,
    ribbon("progress"),
  );

  append(el, [
    h("section.card", null, [
      h("div.progress-bar", { role: "progressbar", "aria-valuenow": progress.percent_complete, "aria-valuemin": 0, "aria-valuemax": 100 }, [
        h("div.progress-fill", { style: `width:${progress.percent_complete}%` }),
      ]),
      h("div.progress-counts", null, [
        pill(`${progress.clips_accepted} accepted`, "pass"),
        pill(`${progress.clips_generating} in flight`, "neutral"),
        progress.clips_escalated > 0 ? pill(`${progress.clips_escalated} need you`, "blocking") : null,
        pill(job.status, job.status === "paused" ? "degrading" : "neutral"),
      ]),
      progress.paused_explanation === null ? null : h("p.pause-note", { text: progress.paused_explanation }),
      spendSection(spend),
      h("div.actions", null, [
        job.status === "complete" ? h("button.primary", { text: "See the delivered film", onclick: props.onViewDelivery }) : null,
        ["complete", "cancelled", "failed"].includes(job.status)
          ? null
          : h("button.ghost", { text: "Cancel this job", onclick: props.onCancel }),
      ]),
    ]),

    props.paywall === null ? null : paywallPanel(props.paywall, { onTopUp: props.onTopUp, onSubscribe: props.onSubscribe }),

    escalations.length === 0 ? null : escalationSection(props, escalations, clips),

    h("section.card", null, [
      h("h3", { text: "Every clip" }),
      h("p", { text: "Attempts are charged as they happen, so the counter below is money already spent." }),
      clipGrid(props, clips, cap),
    ]),
  ]);
  return el;
}

function spendSection(spend) {
  return h("div.spend", null, [
    definitions([
      ["Spent so far", `${spend.consumed} credits`],
      ["Reserved", `${spend.reserved} credits`],
      ["Ceiling you approved", `${spend.ceiling} credits`],
      ["Left inside the ceiling", `${spend.remaining_to_ceiling} credits`],
    ]),
    spend.over_ceiling
      ? h("p.warn", { text: `Spend has passed the ceiling you approved (${spend.consumed} of ${spend.ceiling}). This should not happen — do not approve further work until it is explained.` })
      : null,
  ]);
}

/** Escalations: the sheet, the number, and every option with its price. */
function escalationSection(props, escalations, clips) {
  const card = h("section.card.escalations", null, [
    h("h3", { text: `${escalations.length} clip${escalations.length === 1 ? "" : "s"} need your decision` }),
    h("p", {
      text: "These reached the attempt cap you approved, so nothing more is being spent on them until you choose. Two of the choices are free.",
    }),
  ]);

  for (const raw of escalations) {
    const clip = clips.find((c) => c.clip_id === raw.clip_id) ?? {};
    const view = escalationView(raw, { duration_s: clip.duration_s, resolution: clip.resolution ?? undefined });
    const block = h("article.escalation", null, [
      h("div.escalation-head", null, [h("h4", { text: clip.beat ?? view.clip_id }), h("span.muted", { text: view.clip_id })]),
      view.contact_sheet_url ? h("img.contact-sheet", { src: view.contact_sheet_url, alt: `contact sheet for ${view.clip_id}`, loading: "lazy" }) : null,
      // Verbatim from the engine: the failed metric in plain language.
      h("p.escalation-why", { text: view.explanation }),
      clip.qc ? disclosure("The measurements", metricTable(clip.qc.metrics)) : null,
      h("h5", { text: "What would you like to do?" }),
      h("div.options", null, [
        ...view.free_choices.map((choice) =>
          h("button.option.free", { onclick: () => freeChoiceDialog(props, view, choice) }, [
            h("span.option-title", { text: choice.label }),
            h("span.option-cost", { text: "free" }),
            h("span.option-detail", { text: choice.detail }),
          ]),
        ),
        ...view.options.map((option) =>
          h("button.option", {
            disabled: !option.priced,
            onclick: () => regenerateDialog(props, view, clip, option),
          }, [
            h("span.option-title", { text: `Try a ${String(option.device_family).replace(/_/g, " ")} device` }),
            h("span.option-cost", { text: option.cost_line }),
            h("span.option-detail", { text: option.description }),
          ]),
        ),
      ]),
    ]);
    append(card, [block]);
  }
  return card;
}

/**
 * The paid way out. The confirm button states the charge, because a dialog whose
 * button says "OK" where it could say "Spend 8 credits" is not a disclosure.
 */
function regenerateDialog(props, view, clip, option) {
  const quoted = option?.credit_cost ?? null;
  // `ClipStatus` now carries the length and the resolution, so this is priced from
  // the job response itself rather than from a join or an assumption.
  const fallback = clip.duration_s
    ? regenerateCost({ duration_s: clip.duration_s }, clip.resolution ? { resolution: clip.resolution } : {})
    : null;
  const credits = quoted ?? fallback?.credits ?? null;
  let note = "";

  const body = [
    h("p", { text: option ? option.description : "Generate this clip again." }),
    definitions([
      ["Clip", clip.beat ?? view.clip_id],
      ["Length", clip.duration_s ? `${clip.duration_s}s` : null],
      ["Device", option?.device_family ? String(option.device_family).replace(/_/g, " ") : null],
      ["Attempts already charged", String(clip.attempt ?? 0)],
    ]),
    h("p.charge-note", {
      text:
        credits === null
          ? "The cost of this attempt was not quoted. Do not confirm until it is — you are charged whether or not you like the result."
          : `This will charge ${credits} credits now. You are charged for the attempt whether or not you prefer the result, because a regeneration you asked for is taste rather than a defect.`,
    }),
    quoted === null && fallback !== null
      ? h("p.muted", { text: "Figure calculated in the browser from the clip's length — the server did not quote this option." })
      : null,
    h("label", null, [
      h("span", { text: "What should be different? (sent to the planner in your own words)" }),
      h("textarea", { rows: 3, placeholder: "e.g. it stops moving at the end — keep everyone walking right through", oninput: (e) => (note = e.target.value) }),
    ]),
  ];

  dialog({
    title: "Generate this clip again",
    body,
    confirmLabel: credits === null ? "Cost unknown — cannot confirm" : `Spend ${credits} credits`,
    confirmDisabled: credits === null,
    onConfirm: () => props.onRegenerate(view.clip_id, { note, device_family: option?.device_family }),
  });
}

/**
 * The two free resolutions. Confirmed as deliberately as the paid ones, and each
 * takes a justification: accepting a clip the QC engine rejected is a judgement
 * the contract records against the actor (AC-G-04), not a dismissal.
 */
function freeChoiceDialog(props, view, choice) {
  let justification = "";
  dialog({
    title: choice.label,
    body: [
      h("p", { text: choice.detail }),
      h("p.free-note", { text: "This costs nothing — nothing is generated." }),
      h("label", null, [
        h("span", { text: choice.justification_prompt }),
        h("textarea", {
          rows: 2,
          placeholder:
            choice.decision === "accept_as_is"
              ? "e.g. the hold at the end reads as a deliberate beat here"
              : "e.g. the film works without this moment",
          oninput: (e) => (justification = e.target.value),
        }),
      ]),
    ],
    confirmLabel: choice.label,
    onConfirm: () => props.onResolveEscalation(view.clip_id, buildEscalationDecision(choice.decision, justification)),
  });
}

function clipGrid(props, clips, cap) {
  const grid = h("div.clip-grid");
  for (const clip of clips) {
    const failed = failedMetrics(clip);
    append(grid, [
      h("article.clip-tile", { class: `status-${clip.status}` }, [
        clip.contact_sheet_url
          ? h("img.tile-sheet", { src: clip.contact_sheet_url, alt: `frames from ${clip.clip_id}`, loading: "lazy" })
          : h("div.tile-sheet.placeholder", { text: "not generated yet" }),
        h("div.tile-body", null, [
          h("div.tile-head", null, [
            h("span.muted", { text: clip.clip_id }),
            pill(clip.status, statusKind(clip.status)),
          ]),
          h("p.tile-beat", { text: clip.beat ?? "" }),
          h("p.tile-meta", {
            text: [
              clip.duration_s ? `${clip.duration_s}s` : null,
              clip.device_family,
              cap ? `attempt ${clip.attempt ?? 0} of ${cap}` : clip.attempt ? `attempt ${clip.attempt}` : null,
            ]
              .filter((s) => s)
              .join(" · "),
          }),
          failed.length > 0 ? h("p.tile-failed", { text: failed.map((m) => m.display).join(" · ") }) : null,
          clip.qc ? disclosure("Measurements", metricTable(clip.qc.metrics)) : null,
          h("div.tile-actions", null, [
            clip.preview_url ? h("a.link", { href: clip.preview_url, target: "_blank", rel: "noopener", text: "Open preview" }) : null,
            clip.status === "accepted"
              ? h("button.ghost.small", { text: "Generate again", onclick: () => regenerateDialog(props, { clip_id: clip.clip_id }, clip, null) })
              : null,
          ]),
        ]),
      ]),
    ]);
  }
  return grid;
}

function statusKind(status) {
  if (status === "accepted") return "pass";
  if (status === "escalated" || status === "rejected") return "blocking";
  if (status === "generating" || status === "qc" || status === "queued") return "degrading";
  return "neutral";
}
