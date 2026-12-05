/**
 * Gate B — the storyboard / beat table. The screen the real user asked for by
 * name, and the last one that is free.
 *
 * What it must show, from `openapi.yaml`'s own description of the endpoint: the
 * route, each clip's duration, its device family, the compiled prompt, the static
 * validation result, and the credit estimate with its ceiling. Plus three things
 * the contract implies but does not say outright:
 *
 *  1. **The attempt cap selector moves the ceiling.** The cap is the user's only
 *     protection under attempt-based billing, so choosing it is part of this
 *     screen and the number must move as they choose.
 *  2. **V10/V11's absence is stated.** They cannot be checked before generation,
 *     and a user who thinks Gate B validated everything was misled about what
 *     they approved.
 *  3. **A finding is advice, never a refusal.** Every one of V1-V12 can be
 *     overridden here with a recorded reason. The screen's job is to put the
 *     measurement in front of someone while changing it is still free — not to
 *     decide for them. We are not the model; the provider enforces its own terms
 *     on what we forward, so a refusal here could only block something it was
 *     willing to generate.
 */

import { h, append, definitions, disclosure, pill, text } from "../dom.js";
import { screen, capPicker, costLine, paywallPanel, ribbon, severityKind, spinner } from "../components.js";
import { beatTable, storyboardApprovalState, buildStoryboardDecision, isAcknowledged } from "../../domain/storyboard.js";
import { quoteForGateB } from "../../api/adapter.js";
import { gateBApprovalState } from "../../domain/paywall.js";

/**
 * @param {{
 *   storyboard: any, credits: any, project: any, waiting: boolean,
 *   draft: {cap: number, overrides: Record<string,string>, rejectReason: string},
 *   onDraftChange: (patch: any) => void,
 *   onApprove: (body: any, quote: any) => void,
 *   onReject: (body: any) => void,
 *   onTopUp: (credits: number) => void,
 *   onSubscribe: () => void,
 * }} props
 */
export function gateBScreen(props) {
  const { storyboard, credits, waiting, draft } = props;
  if (waiting || storyboard === null) {
    return screen(
      "Gate B · storyboard",
      "Planning the route from your approved photos.",
      ribbon("gate-b"),
      spinner("Building the beat table — this needs no payment and can be left and come back to."),
    );
  }

  const table = beatTable(storyboard);
  const quote = quoteForGateB(storyboard, { retryBudgetPerClip: draft.cap });
  const validation = storyboardApprovalState(table, draft.overrides);
  const payment = gateBApprovalState(quote, credits);
  const canApprove = validation.can_approve && payment.can_approve;

  const view = screen(
    "Gate B · storyboard",
    `${table.total_clips} clips in ${table.segments.length} segments, ${table.total_duration_s}s of generation. Everything on this page is still free.`,
    ribbon("gate-b"),
  );

  append(view, [
    editorEntry(props),
    quoteSection(props, quote),
    validationSection(table, validation, draft, props.onDraftChange),
    deferredNote(table),
    beatTableSection(table),
    payment.paywall === null ? null : paywallPanel(payment.paywall, { onTopUp: props.onTopUp, onSubscribe: props.onSubscribe }),
    decisionSection(props, quote, canApprove, validation, payment),
  ]);
  return view;
}

/**
 * The way into the storyboard editor.
 *
 * Gate B is where this route stops being something the user may only accept or
 * reject. Rejecting still exists and is still free, but "ask for a different route
 * and see what you get" is a poor answer when the thing the user wants to change is
 * one join out of twenty-three — which was the owner's point in filing the decision
 * that created the editor. Rendered as a `ghost` button rather than a primary one on
 * purpose: the proposal is meant to be good enough to approve unedited
 * (`AC-M2-20`), so editing is offered, not urged.
 *
 * Optional prop: a caller that has not wired the editor yet simply does not get the
 * card, rather than getting a button that does nothing.
 */
function editorEntry(props) {
  if (typeof props.onEdit !== "function") return null;
  return h("section.card.editor-entry", null, [
    h("h3", { text: "Not quite the film you had in mind?" }),
    h("p", {
      text:
        "You can move the photos into your own order and choose the transition for any join yourself, before anything " +
        "is generated. Every transition is available on every join, and changing your mind here costs nothing.",
    }),
    h("button.ghost.edit-storyboard", {
      text: "Arrange the order and transitions",
      onclick: () => props.onEdit(),
    }),
  ]);
}

/** The quote, and the cap selector that moves it. */
function quoteSection(props, quote) {
  const { draft, onDraftChange } = props;
  return h("section.card.quote-card", null, [
    h("h3", { text: "What this will cost" }),
    h("p", { text: "Every attempt is charged, including one the quality checks then reject. That is why you set the cap, not us." }),
    capPicker(draft.cap, (cap) => onDraftChange({ cap })),
    costLine(quote),
    h("p.cost-note", {
      text: `The ceiling is reserved when you approve, segment by segment, and the unused remainder is released as each segment finishes. A single clip can never spend more than ${quote.per_clip[0]?.hard_ceiling_credits ?? 0} credits however the attempts go.`,
    }),
  ]);
}

/** Static validation — V1-V9 only, with overrides where the contract allows them. */
function validationSection(table, validation, draft, onDraftChange) {
  const findings = [
    ...table.clips.flatMap((c) => c.violations.map((v) => ({ ...v, clip_id: c.clip_id }))),
    // Findings about the film rather than one clip. Rendered here too: a blocking
    // violation nobody showed is a film approved on a false premise.
    ...(table.film_level ?? []),
  ];
  const card = h("section.card", null, [
    h("h3", { text: `Before you spend · ${findings.length === 0 ? "nothing to flag" : `${findings.length} thing${findings.length === 1 ? "" : "s"} to look at`}` }),
    h("p", {
      text:
        "Twelve checks run over the plan before anything is generated, so acting on one costs nothing. " +
        "They are advice, not permission: each one is something that went wrong while making a real film, " +
        "measured here so you know about it before you spend rather than after. You decide every one of them.",
    }),
  ]);

  if (findings.length === 0) {
    append(card, [
      h("p.ok", { text: "All twelve checks ran and found nothing worth raising on this route." }),
    ]);
  }

  for (const finding of findings) {
    const resolved = finding.overridden === true || isAcknowledged(draft.overrides, finding.rule_id);
    const row = h("div.finding", { class: `${finding.severity}${resolved ? " resolved" : ""}` }, [
      h("div.finding-head", null, [
        pill(finding.rule_id, severityKind(finding.severity)),
        h("span.finding-clip", { text: finding.clip_id ?? "the whole film" }),
        pill(finding.severity === "blocking" ? "worth a look" : finding.severity, severityKind(finding.severity)),
        resolved ? pill("acknowledged", "pass") : null,
      ]),
      // The evidence, verbatim. This is the part with the value in it: the whole
      // point is telling someone a join will read as a dissolve, or that a prompt
      // asks a real colleague to speak, while it is still free to change.
      h("p.finding-message", { text: finding.message }),
      finding.suggested_repair ? h("p.finding-repair", { text: `One way to fix it: ${finding.suggested_repair}` }) : null,
    ]);

    if (finding.overridden === true) {
      append(row, [h("p.muted", { text: "Already acknowledged on an earlier pass." })]);
    } else {
      append(row, [acknowledgeControl(finding, resolved, draft, onDraftChange)]);
    }
    append(card, [row]);
  }
  return card;
}

/**
 * One button per finding. No text is required: an empty value means "understood"
 * and the server treats it as a complete answer, so the user is not asked to
 * explain themselves to a system before proceeding with their own photographs.
 *
 * Three things this keeps deliberately:
 *
 *  - **One click per finding, and nothing pre-clicked.** There is no
 *    "acknowledge all": a single button that clears a page of findings makes bulk
 *    dismissal the easy path, and the point is acknowledging something you have
 *    actually read.
 *  - **Undo.** A misclick has to be reversible, or the "deliberate act" is only
 *    deliberate the first time.
 *  - **An optional note, off the main path.** Behind a disclosure, for teams that
 *    do want a written record. Never required, never in the way.
 */
function acknowledgeControl(finding, resolved, draft, onDraftChange) {
  const rule = finding.rule_id;

  if (!resolved) {
    return h("div.ack", null, [
      h("button.ack-button", {
        text: "Understood",
        "aria-label": `Acknowledge ${rule} and continue`,
        onclick: () => onDraftChange({ overrides: { ...draft.overrides, [rule]: "" } }),
      }),
      h("span.ack-hint", { text: "One click and you can carry on — nothing to write unless you want to." }),
    ]);
  }

  const note = draft.overrides[rule] ?? "";
  return h("div.ack.ack-done", null, [
    h("span.ack-state", { text: "Understood — you have seen this one." }),
    h("button.ghost.small", {
      text: "Undo",
      "aria-label": `Undo acknowledgement of ${rule}`,
      onclick: () => {
        const next = { ...draft.overrides };
        delete next[rule];
        onDraftChange({ overrides: next });
      },
    }),
    disclosure(
      note === "" ? "Add a note (optional)" : "Note added",
      h("label", null, [
        h("span", { text: "Anything you want recorded alongside this decision:" }),
        h("input", {
          type: "text",
          value: note,
          placeholder: "e.g. the repeat is intentional, the two shots are far apart in the film",
          oninput: (e) => onDraftChange({ overrides: { ...draft.overrides, [rule]: e.target.value } }),
        }),
      ]),
    ),
  ]);
}

/** The absence of V10/V11, stated rather than hidden. */
function deferredNote(table) {
  return h("section.card.deferred", null, [
    h("h3", { text: `Not checked yet: ${table.deferred_rules.join(" and ")}` }),
    h("p", { text: table.deferred_rules_note }),
  ]);
}

/** The beat table itself, grouped by segment. */
function beatTableSection(table) {
  const card = h("section.card", null, [
    h("h3", { text: "The beat table" }),
    h("p", {
      text: "One row per clip, in order. Clips inside a segment chain from each other's real last frame; segments are hard cuts and generate in parallel.",
    }),
  ]);

  for (const segment of table.segments) {
    const seg = h("div.segment", null, [
      h("div.segment-head", null, [
        h("h4", { text: `Segment ${segment.ordinal}` }),
        h("span.muted", { text: `${segment.clips.length} clips · ${segment.duration_s}s · ${segment.chains ? "chained" : "single clip"}` }),
      ]),
    ]);
    for (const clip of segment.clips) append(seg, [clipRowView(clip)]);
    append(card, [seg]);
  }
  if (table.orphans.length > 0) {
    const stray = h("div.segment.orphans", null, [
      h("h4", { text: "Not in any segment" }),
      h("p.warn", { text: "These clips are in the route but no segment claims them. They are shown so they cannot be approved unseen." }),
    ]);
    for (const clip of table.orphans) append(stray, [clipRowView(clip)]);
    append(card, [stray]);
  }
  return card;
}

function clipRowView(clip) {
  const row = h("article.clip-row", { class: clip.blocking.length > 0 ? "has-blocking" : "" }, [
    h("div.clip-ordinal", { text: String(clip.ordinal ?? "") }),
    h("div.clip-main", null, [
      h("p.clip-beat", { text: clip.beat ?? "" }),
      h("div.clip-meta", null, [
        pill(clip.role, clip.role === "hard_cut" ? "hard-cut" : "neutral"),
        h("span", { text: `${clip.duration_s}s` }),
        h("span.device", { text: clip.device_family }),
        clip.device_id ? h("span.muted", { text: clip.device_id }) : null,
      ]),
      clip.occluder_summary ? h("p.clip-occluder", { text: `Occluder: ${clip.occluder_summary}` }) : null,
      clip.violations.length > 0
        ? h("p.clip-violations", { text: clip.violations.map((v) => `${v.rule_id} ${v.severity}`).join(" · ") })
        : null,
      disclosure("The prompt that will be sent", h("pre.prompt", { text: clip.compiled_prompt ?? "" })),
    ]),
  ]);
  return row;
}

/** Approve or reject — both are offered, and only one of them costs anything. */
function decisionSection(props, quote, canApprove, validation, payment) {
  const { draft, onDraftChange } = props;
  const why = validation.why ?? (payment.can_approve ? null : payment.paywall?.title);

  return h("section.card.decision", null, [
    h("h3", { text: "Your decision" }),
    // Never a refusal: when approval is held, this says which note is missing and
    // the finding above it has the box to write it in.
    why === null ? null : h("p.warn", { text: why }),
    validation.can_approve || validation.needs_acknowledgement.length === 0
      ? null
      : h("p.muted", {
          text: `Nothing here stops you going ahead — press Understood on ${validation.needs_acknowledgement.join(", ")} and approval unlocks.`,
        }),
    h("div.actions", null, [
      h("button.primary", {
        text: `Approve and spend up to ${quote.ceiling_credits} credits`,
        disabled: !canApprove,
        onclick: () =>
          props.onApprove(
            buildStoryboardDecision({
              retryBudgetPerClip: draft.cap,
              acceptCeilingCredits: quote.ceiling_credits,
              overrides: draft.overrides,
            }),
            quote,
          ),
      }),
    ]),
    h("hr"),
    h("div.reject-block", null, [
      h("h4", { text: "Or ask for a different route" }),
      h("p", { text: "This costs nothing — no credits are reserved until you approve. Say what to change and planning starts again." }),
      h("label", null, [
        h("span", { text: "What should be different?" }),
        h("input", {
          type: "text",
          value: draft.rejectReason,
          placeholder: "e.g. bring the long table earlier, and fewer clips inside the plant",
          oninput: (e) => onDraftChange({ rejectReason: e.target.value }),
        }),
      ]),
      h("button.ghost", {
        text: "Reject and re-plan (free)",
        disabled: draft.rejectReason.trim() === "",
        onclick: () => props.onReject(buildStoryboardDecision({ reject: true, reason: draft.rejectReason })),
      }),
    ]),
  ]);
}
