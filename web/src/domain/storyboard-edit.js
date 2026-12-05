/**
 * The storyboard editor's model. Pure, synchronous, and the only place that knows
 * what an edit *is*.
 *
 * The owner's words, which are the whole specification: *"the user can arrange the
 * images order and choose the transition effect between each in a nice UI section
 * before he generate."* So there are exactly two edits — an order and a per-join
 * transition — and this module turns the storyboard the server sent plus those two
 * edits into rows a screen can render.
 *
 * ## The one thing that must not be got wrong
 *
 * **A join is identified by its two photos, never by its position.** `JoinChoice`
 * in `src/pfs_planning/planner.py` says so in its own docstring, and the reason is
 * not stylistic: reordering the photos shifts every ordinal, so an ordinal-keyed
 * choice silently reattaches to a different pair of photos. That produces a film
 * that plays perfectly and is wrong, which is the worst class of bug this product
 * can ship — nothing fails, nobody is told, and the user paid for it.
 *
 * The consequence is uncomfortable and is kept rather than smoothed over: after a
 * reorder, a choice whose two photos are no longer next to each other applies to
 * no join at all. It is neither dropped nor moved. It is reported as **detached**
 * so the screen can say which choices stopped applying and let the user decide.
 * Quietly reattaching it by position is the bug above; quietly deleting it loses a
 * decision the user made without telling them.
 *
 * ## Cost
 *
 * This module never invents a price for an edited film. Changing a transition can
 * change what a clip costs, and a join the planner has never seen has no duration
 * at all — so the answer is *unknown until the server re-plans*, and
 * `editedCostState` says exactly that. `AC-M2-13` and `AC-M2-14` are binding here:
 * a figure must state whose it is, and a charged action whose cost is unknown is
 * disabled rather than guessed at. A quote the browser invented while implying it
 * was the server's is worse than either option.
 */

import { quoteForGateB } from "../api/adapter.js";
import { localWarningsFor, transitionOption, transitionOptionsFor } from "./transitions.js";

/**
 * A join's identity: the two photo ids, in order.
 *
 * `->` is safe as a separator because these are opaque server ids and the key
 * never round-trips to the server — `buildStoryboardEdit` sends `from_photo` and
 * `to_photo` as their own fields, exactly as `JoinChoice` declares them.
 *
 * @param {string} fromPhoto @param {string} toPhoto
 */
export function joinKey(fromPhoto, toPhoto) {
  return `${fromPhoto}->${toPhoto}`;
}

/**
 * The running order the planner proposed, read out of the route it returned.
 *
 * `Storyboard` has no `photo_order` field — the route *is* the order, as a chain of
 * `from_photo`/`to_photo` pairs (`openapi.yaml`, `ClipPlan`). Walking it is
 * therefore reading the server's answer rather than reconstructing it. A pair whose
 * `from_photo` does not continue the chain is appended rather than assumed away: a
 * route with a discontinuity is something to show, not to silently repair.
 *
 * @param {{from_photo?: string, to_photo?: string}[]} route
 */
export function photoOrderFromRoute(route = []) {
  /** @type {string[]} */
  const order = [];
  const seen = new Set();
  const push = (id) => {
    if (id === undefined || id === null || id === "" || seen.has(id)) return;
    seen.add(id);
    order.push(id);
  };
  for (const clip of route) {
    push(clip.from_photo);
    push(clip.to_photo);
  }
  return order;
}

/** An empty edit — the state the screen opens in, before the user touches anything. */
export function emptyEdit() {
  return { photo_order: null, choices: {} };
}

/**
 * Move one photo one place up or down. Returns a **new** order.
 *
 * Up/down rather than drag-and-drop, for two reasons that both matter here: there
 * is no drag-and-drop without a library and there are no libraries, and a keyboard
 * user gets the same interaction as everyone else instead of a worse one.
 *
 * An out-of-range move returns the order unchanged rather than throwing — the
 * button is disabled at the ends anyway, and a double-click at the top of the list
 * should do nothing rather than break the screen.
 *
 * @param {string[]} order @param {string} photoId @param {number} delta -1 or +1
 */
export function movePhoto(order, photoId, delta) {
  const from = order.indexOf(photoId);
  if (from === -1) return order;
  const to = from + delta;
  if (to < 0 || to >= order.length) return order;
  const next = [...order];
  next.splice(to, 0, ...next.splice(from, 1));
  return next;
}

/**
 * Record a transition choice for one join. `deviceId` of `null` is a deliberate
 * hard cut, which is a legitimate choice and not an absence of one.
 *
 * A new choice resets `acknowledged` to false on purpose. The warnings belong to
 * the device, so a user who acknowledged the confetti warning and then switched to
 * something else has not acknowledged anything about the new choice — carrying the
 * flag over would mean a warning was never shown for the choice it applies to.
 *
 * @param {{photo_order: string[]|null, choices: Record<string, any>}} edit
 * @param {{fromPhoto: string, toPhoto: string, deviceId: string|null}} choice
 */
export function withChoice(edit, { fromPhoto, toPhoto, deviceId }) {
  const key = joinKey(fromPhoto, toPhoto);
  return {
    ...edit,
    choices: {
      ...edit.choices,
      [key]: { from_photo: fromPhoto, to_photo: toPhoto, device_id: deviceId ?? null, acknowledged: false },
    },
  };
}

/**
 * The "Understood" button, for one join.
 *
 * One button, no typed justification — the owner's words: *"why should I explain to
 * a system, who cares?"*. What makes the decision attributable is the actor and the
 * timestamp, which the server records either way, not prose the user was made to
 * write to get past a screen.
 *
 * Acknowledging a join the user has not otherwise changed still creates a choice
 * carrying the planner's own device. That is correct: the acknowledgement is the
 * thing being recorded, and it has to reach the server keyed to a device or it
 * means nothing.
 *
 * @param {{photo_order: string[]|null, choices: Record<string, any>}} edit
 * @param {{fromPhoto: string, toPhoto: string, deviceId?: string|null}} join
 */
export function withAcknowledgement(edit, { fromPhoto, toPhoto, deviceId = null }) {
  const key = joinKey(fromPhoto, toPhoto);
  const existing = edit.choices[key];
  return {
    ...edit,
    choices: {
      ...edit.choices,
      [key]: {
        from_photo: fromPhoto,
        to_photo: toPhoto,
        device_id: existing === undefined ? (deviceId ?? null) : existing.device_id,
        acknowledged: true,
      },
    },
  };
}

/**
 * Undo one choice, putting the join back under the planner's proposal.
 *
 * @param {{photo_order: string[]|null, choices: Record<string, any>}} edit
 * @param {{fromPhoto: string, toPhoto: string}} join
 */
export function withoutChoice(edit, { fromPhoto, toPhoto }) {
  const choices = { ...edit.choices };
  delete choices[joinKey(fromPhoto, toPhoto)];
  return { ...edit, choices };
}

/** Put the running order back to the planner's. Leaves the transition choices alone. */
export function withoutReorder(edit) {
  return { ...edit, photo_order: null };
}

/**
 * The whole editor, as data.
 *
 * @param {{route?: any[], segments?: any[], validation?: any[], quote?: any}} storyboard
 * @param {{photo_order?: string[]|null, choices?: Record<string, any>}} [edit]
 */
export function editorModel(storyboard, edit = emptyEdit()) {
  const route = storyboard?.route ?? [];
  const plannedOrder = photoOrderFromRoute(route);
  const order = edit.photo_order === null || edit.photo_order === undefined ? plannedOrder : edit.photo_order;
  const choices = edit.choices ?? {};

  // The planner's proposal, keyed the same way a choice is — by the pair, so a
  // reorder cannot make the two disagree about which join they mean.
  const plannedByPair = new Map(route.map((c) => [joinKey(c.from_photo, c.to_photo), c]));
  const advisoriesByClip = advisoriesByClipId(storyboard);
  // The option list is the server's, per film: `Storyboard.devices` exists so the
  // editor needs no second endpoint, and it is authoritative about which devices
  // this film has. This module only supplies the words for them.
  const options = transitionOptionsFor(storyboard?.devices);

  const usedChoiceKeys = new Set();
  const joins = [];
  for (let i = 0; i < order.length - 1; i++) {
    const fromPhoto = order[i];
    const toPhoto = order[i + 1];
    const key = joinKey(fromPhoto, toPhoto);
    const planned = plannedByPair.get(key) ?? null;
    const chosen = choices[key] ?? null;
    if (chosen !== null) usedChoiceKeys.add(key);

    const deviceId = chosen === null ? (planned?.device_id ?? null) : chosen.device_id;
    const option = transitionOption(deviceId, options);
    // The server's objections to what is *planned* for this pair, and the
    // browser's objections to the *device* now selected. Both are shown: the first
    // is evidence about this film, the second is a measurement about the device,
    // and neither substitutes for the other.
    const serverAdvisories = planned === null ? [] : (advisoriesByClip.get(planned.clip_id) ?? []);
    const warnings = [...serverAdvisories, ...localWarningsFor(deviceId, options)];
    const acknowledged = chosen?.acknowledged === true;

    // **Which warnings actually ask for a button.**
    //
    // Keyed on `about`, never on `source`. An objection `about: "clip"` always asks:
    // the planner is saying it broke a rule on *this* clip, and Gate B holds
    // approval on exactly that. A note `about: "device"` on a transition the
    // *planner* chose does not — those risk columns are what the planner ranks
    // devices by, so it has already weighed them, and demanding a click on each
    // would leave the default route needing twenty-three of them. That would break
    // `AC-M2-20`'s whole point: a screen nobody can accept as-is is a screen that
    // has to be hand-driven. The same note on a transition the *user* picked does
    // ask, because then nobody has weighed it yet.
    //
    // Deliberately not `source`: the section that owns a device authors its warning
    // text, so a device note can perfectly well have arrived from the server. Who
    // said it and what it is about are different questions.
    //
    // An objection the server already marks `overridden` is settled — the user
    // pressed Understood, the choice was saved with `acknowledged: true`, and the
    // planner recorded it. Asking again after every save would make the button
    // impossible to finish pressing.
    const openClipObjections = warnings.filter((w) => w.about === "clip" && w.overridden !== true);
    const mustAcknowledge = openClipObjections.length > 0 || (chosen !== null && warnings.length > 0);

    joins.push({
      key,
      position: i + 1,
      from_photo: fromPhoto,
      to_photo: toPhoto,
      device_id: deviceId,
      option,
      /** Who decided this join: the user, the planner, or nobody yet. */
      source: chosen !== null ? "you" : planned !== null ? "planner" : "unplanned",
      chosen_by_user: chosen !== null || planned?.chosen_by_user === true,
      acknowledged,
      /** The planner's row for this exact pair, or null for a pair it never saw. */
      planned,
      clip_id: planned?.clip_id ?? null,
      beat: planned?.beat ?? null,
      duration_s: planned?.duration_s ?? null,
      compiled_prompt: planned?.compiled_prompt ?? null,
      warnings,
      /** Warnings still waiting for one press of Understood. */
      needs_acknowledgement: mustAcknowledge && !acknowledged,
    });
  }

  // A choice whose two photos are no longer adjacent. Never reattached by
  // position, never silently dropped — see this module's header.
  const detached = Object.entries(choices)
    .filter(([key]) => !usedChoiceKeys.has(key))
    .map(([key, choice]) => ({
      key,
      from_photo: choice.from_photo,
      to_photo: choice.to_photo,
      device_id: choice.device_id,
      option: transitionOption(choice.device_id, options),
    }));

  const reordered = !sameOrder(order, plannedOrder);
  const changedJoins = joins.filter((j) => j.source === "you" && j.device_id !== (j.planned?.device_id ?? null));
  const unpricedJoins = joins.filter((j) => j.planned === null);

  return {
    /** Every transition this film may use, in the words a person reads. */
    options,
    photo_order: order,
    planned_photo_order: plannedOrder,
    reordered,
    joins,
    detached,
    /** Joins whose warnings the user has not yet pressed Understood on. */
    unacknowledged: joins.filter((j) => j.needs_acknowledgement),
    /** Is there anything to save? */
    dirty: reordered || Object.keys(choices).length > 0,
    /**
     * Why the last quote no longer describes this film. Empty means the figures on
     * screen still apply; anything in it means the cost is not known yet.
     */
    cost_affecting_changes: costAffectingChanges({ reordered, changedJoins, unpricedJoins }),
    changed_join_count: changedJoins.length,
    unpriced_join_count: unpricedJoins.length,
  };
}

/**
 * Every server-side finding, indexed by the clip it is about.
 *
 * Two sources, deliberately. `PlannedClip.advisories` is where the planner records
 * a rule it broke because the corpus left no legal option — the field that replaced
 * `PlanningInfeasible` so the user gets a warned proposal instead of a dead end
 * (`AC-M2-19`). `Storyboard.validation` is the static pass over the whole film.
 * Both are objections about a clip and both belong on its row. Deduped by rule and
 * message, because a finding shown twice reads as two problems.
 */
function advisoriesByClipId(storyboard) {
  /** @type {Map<string, any[]>} */
  const byClip = new Map();
  const add = (clipId, finding) => {
    if (clipId === undefined || clipId === null) return;
    const list = byClip.get(clipId) ?? [];
    const already = list.some((f) => f.rule_id === finding.rule_id && f.message === finding.message);
    // `about: "clip"` is what makes this an objection to *this film* rather than a
    // note about a transition, and that is the distinction the Understood button
    // turns on. `source` answers the separate question of who said it.
    if (!already) list.push({ ...finding, about: "clip", source: finding.source ?? "server" });
    byClip.set(clipId, list);
  };
  for (const clip of storyboard?.route ?? []) {
    for (const advisory of clip.advisories ?? []) add(clip.clip_id, advisory);
  }
  for (const violation of storyboard?.validation ?? []) add(violation.clip_id, violation);
  return byClip;
}

function costAffectingChanges({ reordered, changedJoins, unpricedJoins }) {
  const reasons = [];
  if (reordered) {
    reasons.push("You changed the running order, which changes which photos each clip joins.");
  }
  if (changedJoins.length > 0) {
    reasons.push(
      `You chose a different transition on ${changedJoins.length} join${changedJoins.length === 1 ? "" : "s"}, ` +
        "and a transition can change how long its clip needs to be.",
    );
  }
  if (unpricedJoins.length > 0) {
    reasons.push(
      `${unpricedJoins.length} join${unpricedJoins.length === 1 ? " is" : "s are"} new — ` +
        "the planner has never costed those two photos next to each other.",
    );
  }
  return reasons;
}

/** @param {string[]} a @param {string[]} b */
function sameOrder(a, b) {
  return a.length === b.length && a.every((id, i) => id === b[i]);
}

/**
 * What the screen may say about money, and whether a charged button may be pressed.
 *
 * Three states, and the third is the one that matters:
 *
 *  - **`server`** — no edits, and the selected cap is the one the server quoted.
 *  - **`recomputed_locally`** — no edits, but the user moved the cap, so the browser
 *    re-derived the figures from the server's own stated basis and says so.
 *  - **`unknown`** — there are unsaved edits. No figure is offered at all, the
 *    charged button is disabled, and the screen says what to do about it (save; it
 *    is free). This is `AC-M2-14` applied to the editor: disabled beats a guess,
 *    because the user would be agreeing to a number nobody stands behind.
 *
 * @param {any} storyboard
 * @param {ReturnType<typeof editorModel>} model
 * @param {{retryBudgetPerClip?: number}} [opts]
 */
export function editedCostState(storyboard, model, opts = {}) {
  if (model.cost_affecting_changes.length > 0) {
    return {
      cost_known: false,
      basis: "unknown",
      ceiling_credits: null,
      expected_credits: null,
      quote: null,
      note:
        "The cost of this film is not known while these changes are unsaved. " +
        model.cost_affecting_changes.join(" ") +
        " Saving is free and costs no credits — the planner re-routes and re-quotes, and the figures come back from the server.",
      /** The label a disabled charged button must carry. */
      disabled_reason: "Save your changes first — the cost of the edited film has not been quoted yet.",
    };
  }
  const quote = quoteForGateB(storyboard, { retryBudgetPerClip: opts.retryBudgetPerClip });
  return {
    cost_known: true,
    basis: quote.basis,
    ceiling_credits: quote.ceiling_credits,
    expected_credits: quote.expected_credits,
    quote,
    note: quote.basis_note,
    disabled_reason: null,
  };
}

/**
 * The request body, in the planner's own field names.
 *
 * `photo_order` and `join_choices` are named exactly as `PlanRequest` and
 * `JoinChoice` declare them (`src/pfs_planning/planner.py`, frozen at `59645a8`),
 * so the endpoint can hand this straight to the planner without a translation layer
 * to get wrong.
 *
 * Two deliberate omissions:
 *
 *  - **An unchanged order is not sent.** `photo_order` empty means "you decide",
 *    and a non-empty one is used *verbatim* — so echoing the planner's own order
 *    back would pin it and stop the planner improving the route on a re-plan. The
 *    user did not ask for that by never touching the list.
 *  - **A detached choice is not sent.** It applies to two photos that are no longer
 *    adjacent, so there is no join for it to be about. The screen names them; this
 *    does not smuggle them through.
 *
 * @param {ReturnType<typeof editorModel>} model
 */
export function buildStoryboardEdit(model) {
  /** @type {{photo_order?: string[], join_choices?: any[]}} */
  const body = {};
  if (model.reordered) body.photo_order = [...model.photo_order];

  const joinChoices = model.joins
    .filter((j) => j.source === "you")
    .map((j) => ({
      from_photo: j.from_photo,
      to_photo: j.to_photo,
      device_id: j.device_id,
      acknowledged: j.acknowledged,
    }));
  if (joinChoices.length > 0) body.join_choices = joinChoices;

  if (Object.keys(body).length === 0) {
    throw new Error("nothing to save — the order is the planner's and no transition was changed");
  }
  return body;
}
