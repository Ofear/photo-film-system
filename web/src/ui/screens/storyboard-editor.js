/**
 * The storyboard editor — the screen the owner asked for in their own words:
 * *"the user can arrange the images order and choose the transition effect between
 * each in a nice UI section before he generate."*
 *
 * It is the last screen before money is committed, and it exists because the
 * planner used to dead-end. On a route of consecutive identity changes there are
 * only three legal device families against a variety window of three, so the fourth
 * clip had no legal option and the user got `PlanningInfeasible` — no route, no
 * film, nothing to act on
 * (`docs/ccr/planning-identity-change-routes-are-unplannable.md`). The owner's
 * answer was not to bend a planner constraint but to hand the decision over: the
 * planner proposes, and this screen is where a person decides.
 *
 * Four things it must get right, and each is a rule with a reason behind it:
 *
 *  1. **A join is its two photos.** The picker's value is written back keyed by
 *     `from_photo`/`to_photo`, never by position, because reordering shifts every
 *     position and a choice that reattaches itself to a different pair produces a
 *     film that plays and is wrong. When a reorder leaves a choice with no adjacent
 *     pair, the screen says so rather than moving or dropping it.
 *  2. **Every option is offered, in words.** All twelve devices plus a deliberate
 *     hard cut, each with a sentence, what it needs, and what has been measured
 *     against it. The two that produce the cross-dissolve rejected four times carry
 *     the loudest warning in the product and are **still selectable** (`AC-M2-18`).
 *  3. **A warning is shown, never enforced.** The objection and its evidence, one
 *     "Understood", and the choice is kept either way. No typed justification —
 *     *"why should I explain to a system, who cares?"*.
 *  4. **The cost is never invented.** While there are unsaved edits nobody has
 *     priced the edited film, so no figure is shown and the charged button is
 *     disabled with the reason on it (`AC-M2-13`, `AC-M2-14`). Saving is free.
 */

import { h, append, definitions, disclosure, pill } from "../dom.js";
import { screen, capPicker, costLine, paywallPanel, ribbon, severityKind, spinner } from "../components.js";
import {
  buildStoryboardEdit,
  editedCostState,
  editorModel,
  emptyEdit,
  movePhoto,
  photoOrderFromRoute,
  withAcknowledgement,
  withChoice,
  withoutChoice,
  withoutReorder,
} from "../../domain/storyboard-edit.js";
import { buildStoryboardDecision } from "../../domain/storyboard.js";
import { gateBApprovalState } from "../../domain/paywall.js";

/**
 * The `<select>` value that means a hard cut.
 *
 * A sentinel is needed because a device id of `null` cannot be an option value and
 * an empty string would be indistinguishable from "nothing chosen" — and a hard cut
 * is a deliberate choice, not the absence of one.
 */
export const HARD_CUT_VALUE = "__hard_cut__";

/** @param {string} value */
export function deviceIdFromValue(value) {
  return value === HARD_CUT_VALUE || value === "" || value === undefined || value === null ? null : value;
}

/**
 * @param {{
 *   storyboard: any, credits: any, waiting: boolean, saving?: boolean,
 *   draft: {cap: number, edit: {photo_order: string[]|null, choices: Record<string, any>}},
 *   onDraftChange: (patch: any) => void,
 *   onSave: (body: any) => void,
 *   onApprove: (body: any, quote: any) => void,
 *   onBack: () => void,
 *   onTopUp?: (credits: number) => void,
 *   onSubscribe?: () => void,
 * }} props
 */
export function storyboardEditorScreen(props) {
  const { storyboard, waiting, draft } = props;
  if (waiting || storyboard === null || storyboard === undefined) {
    return screen(
      "Arrange your film",
      "Planning a first route from your approved photos.",
      ribbon("gate-b"),
      spinner("Working out an order and a transition for every join — this costs nothing."),
    );
  }

  const edit = draft.edit ?? emptyEdit();
  const model = editorModel(storyboard, edit);
  const cost = editedCostState(storyboard, model, { retryBudgetPerClip: draft.cap });

  const view = screen(
    "Arrange your film",
    `${model.photo_order.length} photos, ${model.joins.length} joins between them. ` +
      "Move a photo, or change how any two are joined. Nothing here costs anything, and nothing is generated until you approve.",
    ribbon("gate-b"),
  );

  append(view, [
    proposalNote(model),
    detachedNote(props, model),
    orderSection(props, model),
    joinsSection(props, model),
    optionReference(model.options),
    costSection(props, model, cost),
    decisionSection(props, model, cost),
  ]);
  return view;
}

/**
 * What the planner did, and that it is a proposal.
 *
 * Worth its own paragraph because the alternative reading — that these are settings
 * the system requires — is exactly what the CCR was filed against. The default
 * route is also deliberately good enough to accept unedited (`AC-M2-20`: 23 clips,
 * 5 families, largest share 26%), so "change nothing" is a real option and the
 * screen should say so rather than implying 23 decisions are owed.
 */
function proposalNote(model) {
  const userChosen = model.joins.filter((j) => j.chosen_by_user).length;
  return h("section.card.proposal-note", null, [
    h("h3", { text: "This is a proposal, not a setting" }),
    h("p", {
      text:
        "The planner has already chosen an order and a transition for every join, and it is meant to be good enough " +
        "to approve without touching. Change as much or as little as you like — one join, the whole order, or nothing at all.",
    }),
    h("p.muted", {
      text:
        userChosen === 0
          ? "Every join below is the planner's suggestion so far."
          : `${userChosen} of ${model.joins.length} joins are your own choice; the rest are the planner's suggestion.`,
    }),
  ]);
}

/**
 * Choices that stopped applying because their two photos are no longer next to
 * each other.
 *
 * This card is the visible half of the rule that a join is its pair of photos. The
 * tempting behaviours are to move the choice to whatever join now sits in that
 * position (a film that plays and is wrong) or to delete it quietly (losing a
 * decision the user made). So it is named, with the option it was, and the user is
 * offered the only two honest actions: put the photos back together, or discard it.
 */
function detachedNote(props, model) {
  if (model.detached.length === 0) return null;
  const card = h("section.card.detached", null, [
    h("h3", { text: `${model.detached.length} transition${model.detached.length === 1 ? "" : "s"} no longer applies` }),
    h("p.warn", {
      text:
        "A transition belongs to two particular photos, not to a place in the list. After your reordering these " +
        "photos are no longer next to each other, so there is no join left for the choice to be about. It has not been " +
        "moved to a different join and it has not been thrown away — it is waiting here for you to decide.",
    }),
  ]);
  for (const choice of model.detached) {
    append(card, [
      h("div.detached-row", null, [
        h("span.detached-pair", { text: `${choice.from_photo} → ${choice.to_photo}` }),
        h("span.detached-choice", { text: choice.option.label }),
        h("button.ghost.small", {
          text: "Discard this choice",
          "aria-label": `Discard the transition chosen for ${choice.from_photo} to ${choice.to_photo}`,
          onclick: () =>
            props.onDraftChange({
              edit: withoutChoice(props.draft.edit ?? emptyEdit(), { fromPhoto: choice.from_photo, toPhoto: choice.to_photo }),
            }),
        }),
      ]),
    ]);
  }
  return card;
}

/**
 * The running order.
 *
 * Up and down buttons rather than dragging. There is no drag-and-drop library here
 * and there cannot be one (npm is unreachable), but the choice is not only forced:
 * two buttons work from the keyboard, are reachable by a screen reader, and can be
 * tested without simulating a pointer. The ends are disabled rather than wrapping,
 * because a photo silently jumping from the top of the film to the bottom is not
 * what anyone meant to click.
 */
function orderSection(props, model) {
  const card = h("section.card.order-card", null, [
    h("h3", { text: "The order of your photos" }),
    h("p", {
      text:
        "The film runs top to bottom. Moving a photo changes which two photos each transition sits between — the " +
        "transitions you have chosen stay with their own two photos rather than with their place in the list.",
    }),
    model.reordered
      ? h("div.order-actions", null, [
          h("span.muted", { text: "You have changed the order." }),
          h("button.ghost.small", {
            text: "Put the planner's order back",
            onclick: () => props.onDraftChange({ edit: withoutReorder(props.draft.edit ?? emptyEdit()) }),
          }),
        ])
      : null,
  ]);

  const list = h("ol.photo-order", { "aria-label": "Photo order" });
  model.photo_order.forEach((photoId, index) => {
    const movedFrom = model.planned_photo_order.indexOf(photoId);
    append(list, [
      h("li.photo-row", { class: movedFrom !== index ? "moved" : "" }, [
        h("span.photo-index", { text: String(index + 1) }),
        h("span.photo-id", { text: photoId }),
        movedFrom === index
          ? null
          : h("span.photo-moved", { text: `moved from ${movedFrom + 1}` }),
        h("div.photo-move", null, [
          h("button.ghost.small.up", {
            text: "Move up",
            disabled: index === 0,
            "aria-label": `Move ${photoId} earlier in the film`,
            onclick: () => moveTo(props, model, photoId, -1),
          }),
          h("button.ghost.small.down", {
            text: "Move down",
            disabled: index === model.photo_order.length - 1,
            "aria-label": `Move ${photoId} later in the film`,
            onclick: () => moveTo(props, model, photoId, +1),
          }),
        ]),
      ]),
    ]);
  });
  return append(card, [list]);
}

function moveTo(props, model, photoId, delta) {
  const next = movePhoto(model.photo_order, photoId, delta);
  props.onDraftChange({ edit: { ...(props.draft.edit ?? emptyEdit()), photo_order: next } });
}

/** One row per join: the pair, the transition, its warnings, and the prompt. */
function joinsSection(props, model) {
  const card = h("section.card.joins-card", null, [
    h("h3", { text: "How each pair of photos is joined" }),
    h("p", {
      text:
        "One row per join, in film order. Every option is available on every join — where a rule objects to your " +
        "choice you will see the objection and what it is based on, and you can go ahead anyway.",
    }),
  ]);
  for (const join of model.joins) append(card, [joinRow(props, join, model)]);
  return card;
}

function joinRow(props, join, model) {
  const row = h("article.join-row", {
    class: [join.needs_acknowledgement ? "needs-ack" : "", join.source === "unplanned" ? "unplanned" : ""].join(" ").trim(),
    dataset: { join: join.key },
  });

  append(row, [
    h("div.join-head", null, [
      h("span.join-position", { text: `Join ${join.position}` }),
      h("span.join-pair", { text: `${join.from_photo} → ${join.to_photo}` }),
      pill(
        join.source === "you" ? "your choice" : join.source === "planner" ? "the planner's suggestion" : "not planned yet",
        join.source === "you" ? "pass" : join.source === "unplanned" ? "degrading" : "neutral",
      ),
      join.duration_s === null ? null : h("span.muted", { text: `${join.duration_s}s` }),
    ]),
    join.beat === null ? null : h("p.join-beat", { text: join.beat }),
    join.source === "unplanned"
      ? h("p.warn", {
          text:
            "These two photos have not been next to each other before, so the planner has not worked out a length, " +
            "a prompt or a price for this join yet. Save your changes and it will.",
        })
      : null,
    picker(props, join, model.options),
    h("div.join-option-detail", null, [
      h("p.join-description", { text: join.option.description }),
      definitions([
        ["Needs", join.option.requires_plain],
        ["What has been measured", join.option.risk_plain],
        ["Counts as", `${String(join.option.family).replace(/_/g, " ")} — variety is counted by family, not by option`],
      ]),
    ]),
    warningsBlock(props, join),
    join.compiled_prompt === null
      ? null
      : disclosure("The prompt that will be sent for this join", h("pre.prompt", { text: join.compiled_prompt })),
  ]);
  return row;
}

/**
 * The picker itself.
 *
 * A `<select>` rather than thirteen radio buttons per join: on a 23-join film that
 * is 299 radios and a page nobody can read. What the select must not do is show
 * device ids — the user is not reading our code — so every option's label is the
 * plain-language one, the selected option's full description sits directly beneath
 * it, and every option's description is on the page once in "What each transition
 * does" below.
 */
function picker(props, join, allOptions) {
  const options = allOptions.map((option) => {
    const value = option.device_id === null ? HARD_CUT_VALUE : option.device_id;
    return h("option", {
      value,
      selected: option.device_id === join.device_id,
      text: option.planner_proposes === false ? `${option.label} — carries a warning` : option.label,
    });
  });

  return h("label.join-picker", null, [
    h("span.join-picker-label", { text: "Join these two photos by:" }),
    h("select.transition-select", {
      "aria-label": `Transition from ${join.from_photo} to ${join.to_photo}`,
      value: join.device_id === null ? HARD_CUT_VALUE : join.device_id,
      onchange: (e) =>
        props.onDraftChange({
          edit: withChoice(props.draft.edit ?? emptyEdit(), {
            fromPhoto: join.from_photo,
            toPhoto: join.to_photo,
            deviceId: deviceIdFromValue(e.target.value),
          }),
        }),
    }, options),
    join.source === "you"
      ? h("button.ghost.small.revert", {
          text: "Back to the planner's suggestion",
          "aria-label": `Undo your transition choice for ${join.from_photo} to ${join.to_photo}`,
          onclick: () =>
            props.onDraftChange({
              edit: withoutChoice(props.draft.edit ?? emptyEdit(), { fromPhoto: join.from_photo, toPhoto: join.to_photo }),
            }),
        })
      : null,
  ]);
}

/**
 * The objections to this join, and the one button that clears them.
 *
 * Both kinds are shown together and labelled by where they came from. A server
 * advisory is evidence about *this film* — "this erased every head for 0.8s in
 * clip 11" — and only the server has the analysis behind it. A browser warning is a
 * measurement about the *device*, which this page does know. Neither stands in for
 * the other, and showing only one would leave the user acting on half the evidence.
 *
 * One "Understood" per join, nothing pre-pressed, and no bulk control: a single
 * button that cleared every warning on the page would make dismissal the easy path,
 * which is the opposite of the point.
 */
function warningsBlock(props, join) {
  if (join.warnings.length === 0) return null;
  const subject = join.source === "you" ? "choice" : "transition";
  const block = h("div.join-warnings", null, [
    h("h4", {
      text:
        join.warnings.length === 1
          ? `One thing to know about this ${subject}`
          : `${join.warnings.length} things to know about this ${subject}`,
    }),
  ]);

  for (const warning of join.warnings) {
    append(block, [
      h("div.join-warning", { class: warning.severity ?? "degrading" }, [
        h("div.warning-head", null, [
          pill(warning.rule_id ?? "note", severityKind(warning.severity)),
          // Two facts, kept apart: what it is about, and who said it. A user
          // deciding needs both — "the server judged your film" carries different
          // weight from "this page looked the transition up in the library".
          h("span.warning-source", {
            text:
              warning.about === "clip"
                ? "the server checked this against your film"
                : warning.source === "server"
                  ? "about this transition, from the server"
                  : "about this transition, measured and shown by this page",
          }),
        ]),
        h("p.warning-message", { text: warning.message }),
        warning.suggested_repair ? h("p.warning-repair", { text: `One way round it: ${warning.suggested_repair}` }) : null,
      ]),
    ]);
  }

  // A warning about a device the planner itself chose is information, not a
  // question: those risk columns are what it ranked devices by, so it has already
  // weighed them. Asking for a click here would mean twenty-three clicks before an
  // untouched route could be approved.
  if (!join.needs_acknowledgement && !join.acknowledged) {
    append(block, [
      h("p.muted", {
        text:
          "Shown so you know. The planner already weighed this when it picked this transition, so there is nothing " +
          "for you to confirm — change it if you would rather avoid it.",
      }),
    ]);
    return block;
  }

  append(block, [
    join.acknowledged
      ? h("div.ack.ack-done", null, [
          h("span.ack-state", { text: "Understood — you have seen this and kept your choice." }),
        ])
      : h("div.ack", null, [
          h("button.ack-button", {
            text: "Understood",
            "aria-label": `Acknowledge the warnings on the join from ${join.from_photo} to ${join.to_photo} and keep this choice`,
            onclick: () =>
              props.onDraftChange({
                edit: withAcknowledgement(props.draft.edit ?? emptyEdit(), {
                  fromPhoto: join.from_photo,
                  toPhoto: join.to_photo,
                  deviceId: join.device_id,
                }),
              }),
          }),
          h("span.ack-hint", {
            text: "One click and your choice stands. Nothing to write — we only need to know you have seen it.",
          }),
        ]),
  ]);
  return block;
}

/**
 * Every option on the page once, in plain language.
 *
 * Behind a disclosure so it does not push the film off the screen, but present:
 * a picker whose thirteen options are only ever seen as thirteen short labels is a
 * picker that requires knowing the product already.
 */
function optionReference(allOptions) {
  const list = h("div.option-reference");
  for (const option of allOptions) {
    append(list, [
      h("div.option-entry", { class: option.planner_proposes === false ? "warned" : "" }, [
        h("h4", { text: option.label }),
        h("p", { text: option.description }),
        definitions([
          ["Needs", option.requires_plain],
          ["What has been measured", option.risk_plain],
          ["Counts as", String(option.family).replace(/_/g, " ")],
        ]),
        option.planner_proposes === false
          ? h("p.warn", { text: "The planner will never suggest this one. You can still choose it on any join." })
          : null,
      ]),
    ]);
  }
  return h("section.card.reference-card", null, [
    disclosure(`What each transition does — all ${allOptions.length}, in plain words`, list),
  ]);
}

/**
 * The money.
 *
 * Two states and they read completely differently on purpose. With nothing unsaved,
 * the figures are shown with `costLine`, which carries the same basis footnote Gate
 * B uses — the user always knows whether they are reading the server's number or
 * one the browser worked out. With unsaved edits there is **no figure at all**: a
 * reorder creates joins nobody has priced and a transition can change a clip's
 * length, so any number here would be invented. `AC-M2-14` settles what to do about
 * that — show the reason, disable the charged action, and never guess.
 */
function costSection(props, model, cost) {
  const card = h("section.card.quote-card", null, [
    h("h3", { text: "What this will cost" }),
    h("p", { text: "Every attempt is charged, including one the quality checks then reject. That is why you set the cap, not us." }),
    capPicker(props.draft.cap, (cap) => props.onDraftChange({ cap })),
  ]);

  if (cost.cost_known) {
    append(card, [
      costLine(cost.quote),
      h("p.cost-note", {
        text:
          "Nothing is unsaved, so this is the cost of the film exactly as it stands above, at the cap you have selected.",
      }),
    ]);
    return card;
  }

  append(card, [
    h("div.cost-unknown", { role: "note" }, [
      h("strong", { text: "Not costed yet" }),
      h("p.warn", { text: cost.note }),
      h("p.muted", {
        text:
          "We would rather show you nothing than a figure we made up. A number that looked like the server's but was " +
          "guessed here is worse than either — you would be agreeing to something nobody stands behind.",
      }),
    ]),
  ]);
  return card;
}

/**
 * Save, or approve.
 *
 * Save is free and always available while there is anything to save — including
 * with warnings still unacknowledged, because the planner is built to receive a
 * choice as `acknowledged: false` and report its objections un-overridden. That is
 * what lets the objection be shown *before* the button is pressed, which is the
 * whole point of the button.
 *
 * Approve is the existing Gate B path — `buildStoryboardDecision`, the same body
 * `approveStoryboard` already takes. It waits on two things, and neither is a
 * refusal: a cost that is actually known, and one press of Understood on any join
 * whose warnings the user has not seen through. Both are stated with the action
 * that clears them.
 */
function decisionSection(props, model, cost) {
  const payment = cost.cost_known ? gateBApprovalState(cost.quote, props.credits) : { can_approve: false, paywall: null };
  const unacknowledged = model.unacknowledged;
  const canApprove = cost.cost_known && unacknowledged.length === 0 && payment.can_approve && !model.dirty;

  const holds = [];
  if (model.dirty) holds.push(cost.disabled_reason ?? "Save your changes first.");
  if (unacknowledged.length > 0) {
    holds.push(
      `Press Understood on join ${unacknowledged.map((j) => j.position).join(", ")} and approval unlocks. ` +
        "Nothing here stops you going ahead — we only ask that you have seen it.",
    );
  }
  if (!model.dirty && cost.cost_known && !payment.can_approve && payment.paywall !== null) {
    holds.push(payment.paywall.title);
  }

  const section = h("section.card.decision", null, [
    h("h3", { text: "Your decision" }),
    ...holds.map((why) => h("p.warn", { text: why })),
  ]);

  append(section, [
    payment.paywall === null || model.dirty
      ? null
      : paywallPanel(payment.paywall, { onTopUp: props.onTopUp, onSubscribe: props.onSubscribe }),
    h("div.actions", null, [
      h("button.primary.save", {
        text: props.saving === true ? "Saving…" : "Save this order and these transitions (free)",
        disabled: !model.dirty || props.saving === true,
        onclick: () => props.onSave(buildStoryboardEdit(model)),
      }),
      h("button.primary.approve", {
        text: cost.cost_known
          ? `Approve and spend up to ${cost.ceiling_credits} credits`
          : "Cost unknown — cannot approve yet",
        disabled: !canApprove,
        onclick: () =>
          props.onApprove(
            buildStoryboardDecision({
              retryBudgetPerClip: props.draft.cap,
              acceptCeilingCredits: cost.ceiling_credits,
            }),
            cost.quote,
          ),
      }),
      h("button.ghost", { text: "Back to the beat table", onclick: () => props.onBack() }),
    ]),
    h("p.muted", {
      text:
        "Saving costs nothing and can be done as many times as you like — the planner re-routes around your choices " +
        "and quotes the result. Credits are only committed when you approve.",
    }),
  ]);
  return section;
}

/** Re-exported so a caller can derive the opening order without importing two modules. */
export { photoOrderFromRoute };
