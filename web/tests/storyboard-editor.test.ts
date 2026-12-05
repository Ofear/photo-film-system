/**
 * The storyboard editor — `AC-M2-17` and `AC-M2-18`, plus `AC-M2-13`/`AC-M2-14`
 * applied to an edited film.
 *
 * The test this file exists for is "a choice follows its two photos, not its
 * position". Everything else here is worth pinning, but that one is the difference
 * between a film that is wrong and a film that is right — reordering shifts every
 * position, and a choice that silently reattaches produces a film that plays
 * perfectly with the wrong transitions in it. Nothing fails, nobody is told, and the
 * user paid for it.
 */

import { test, describe, before, after } from "node:test";
import assert from "node:assert/strict";
import type { AddressInfo } from "node:net";
import { installFakeDom, textOf } from "./fake-dom.js";

let teardown: () => void;
before(() => {
  teardown = installFakeDom();
});
after(() => teardown());

const {
  editorModel,
  emptyEdit,
  movePhoto,
  photoOrderFromRoute,
  joinKey,
  withChoice,
  withAcknowledgement,
  withoutChoice,
  withoutReorder,
  buildStoryboardEdit,
  editedCostState,
} = await import("../src/domain/storyboard-edit.js");
const { ALL_TRANSITION_OPTIONS, TRANSITION_OPTIONS, HARD_CUT_OPTION, DISSOLVE_WARNING, localWarningsFor, transitionOption } =
  await import("../src/domain/transitions.js");
const { storyboardEditorScreen, HARD_CUT_VALUE, deviceIdFromValue } = await import("../src/ui/screens/storyboard-editor.js");
const { gateBScreen } = await import("../src/ui/screens/gate-b.js");
const { buildRoute, buildSegments, buildValidation } = await import("../mock/fixtures.js");
const { quoteForRoute, RETRY_BUDGET, DRAFT_RESOLUTION } = await import("../src/domain/cost.js");

const route = buildRoute();
const serverQuote = quoteForRoute(route, { retryBudgetPerClip: RETRY_BUDGET.default, resolution: DRAFT_RESOLUTION });
const STORYBOARD = {
  route,
  segments: buildSegments(route),
  validation: buildValidation(route),
  quote: {
    expected_credits: serverQuote.expected_credits,
    ceiling_credits: serverQuote.ceiling_credits,
    currency_estimate: "$90-111",
    retry_budget_per_clip: RETRY_BUDGET.default,
    retry_factor: serverQuote.retry_factor,
    resolution: DRAFT_RESOLUTION,
    per_clip: serverQuote.per_clip.map((c: any) => ({
      clip_id: c.clip_id,
      credits_per_attempt: c.credits_per_attempt,
      ceiling_credits: c.ceiling_credits,
    })),
  },
};

const FUNDED = {
  settled: 900,
  available: 900,
  open_reservations: 0,
  subscription: { active: true, plan: "studio", monthly_allowance: 600, renews_at: "2026-09-15T00:00:00Z" },
};

// ---------------------------------------------------------------------------
// The catalogue
// ---------------------------------------------------------------------------

describe("the transition catalogue speaks to a person, not to the code", () => {
  test("there are thirteen options: a hard cut and the twelve library rows", () => {
    assert.equal(ALL_TRANSITION_OPTIONS.length, 13);
    assert.equal(TRANSITION_OPTIONS.length, 12);
    assert.equal(ALL_TRANSITION_OPTIONS[0], HARD_CUT_OPTION);
  });

  test("every option has a plain-language label that is not its device id", () => {
    for (const option of ALL_TRANSITION_OPTIONS) {
      assert.ok(option.label.length > 0, "every option needs a label");
      assert.notEqual(option.label, option.device_id, `${option.device_id} is showing its internal name`);
      assert.doesNotMatch(option.label, /_/, `${option.device_id}'s label looks like an identifier`);
      // A description, what it needs, and what has been measured — all in words.
      assert.ok(option.description.length > 20, `${option.device_id} needs a real description`);
      assert.ok(option.requires_plain.length > 0, `${option.device_id} must say what it needs`);
      assert.ok(option.risk_plain.length > 0, `${option.device_id} must say what has been measured`);
    }
  });

  test("a deliberate hard cut is a listed option, not the absence of one", () => {
    assert.equal(HARD_CUT_OPTION.device_id, null);
    assert.match(HARD_CUT_OPTION.description, /No transition at all/);
    assert.equal(transitionOption(null), HARD_CUT_OPTION);
    assert.equal(deviceIdFromValue(HARD_CUT_VALUE), null);
    assert.equal(deviceIdFromValue("whip_pan"), "whip_pan");
  });

  test("the two dissolve devices are present, selectable, and carry the loudest warning", () => {
    for (const id of ["confetti_particles", "light_bloom"]) {
      const option = ALL_TRANSITION_OPTIONS.find((o: any) => o.device_id === id);
      assert.ok(option !== undefined, `${id} must be offered — we are not the model`);
      // The library will never propose them; the user may still pick them.
      assert.equal(option.planner_proposes, false);
      const warnings = localWarningsFor(id);
      assert.equal(warnings[0].message, DISSOLVE_WARNING);
      assert.match(DISSOLVE_WARNING, /rejected four times/);
      assert.match(DISSOLVE_WARNING, /It is still your choice/);
    }
  });

  test("a device newer than this page is shown by name rather than blanking the row", () => {
    const option: any = transitionOption("some_new_device");
    assert.equal(option.unknown, true);
    assert.equal(option.label, "some_new_device");
    assert.match(localWarningsFor("some_new_device")[0].message, /newer than this page/);
  });

  test("the measured risks are carried across, not softened", () => {
    // From DEVICE_LIBRARY: architectural_edge is the dead-hold row, and
    // solid_object_past_lens is the only HIGH freeze risk.
    assert.match(localWarningsFor("architectural_edge")[0].message, /0\.67 seconds/);
    assert.match(localWarningsFor("solid_object_past_lens")[0].message, /highest measured chance/);
    // whip_pan measured clean on every column, so it raises nothing.
    assert.deepEqual(localWarningsFor("whip_pan"), []);
    assert.deepEqual(localWarningsFor(null), []);
  });
});

// ---------------------------------------------------------------------------
// The editing model
// ---------------------------------------------------------------------------

describe("the running order comes out of the route the server sent", () => {
  test("23 clips chain into 24 photos, in film order", () => {
    const order = photoOrderFromRoute(route);
    assert.equal(order.length, 24);
    assert.equal(order[0], "asset_001");
    assert.equal(order[23], "asset_024");
  });

  test("a photo is not listed twice even if a pair repeats it", () => {
    const order = photoOrderFromRoute([
      { from_photo: "a", to_photo: "b" },
      { from_photo: "b", to_photo: "c" },
      { from_photo: "a", to_photo: "c" },
    ]);
    assert.deepEqual(order, ["a", "b", "c"]);
  });

  test("moving a photo up and down, and doing nothing at the ends", () => {
    const order = ["a", "b", "c"];
    assert.deepEqual(movePhoto(order, "c", -1), ["a", "c", "b"]);
    assert.deepEqual(movePhoto(order, "a", +1), ["b", "a", "c"]);
    assert.deepEqual(movePhoto(order, "a", -1), order, "no wrap-around at the top");
    assert.deepEqual(movePhoto(order, "c", +1), order, "no wrap-around at the bottom");
    assert.deepEqual(movePhoto(order, "zz", -1), order, "an unknown photo changes nothing");
    assert.deepEqual(order, ["a", "b", "c"], "the input is never mutated");
  });
});

describe("a join is its two photos, never its position", () => {
  const small = {
    route: [
      { clip_id: "clip_01", ordinal: 1, from_photo: "p1", to_photo: "p2", device_id: "whip_pan", device_family: "camera_motion", duration_s: 5, beat: "one" },
      { clip_id: "clip_02", ordinal: 2, from_photo: "p2", to_photo: "p3", device_id: "cloth_billow", device_family: "object_occlusion", duration_s: 5, beat: "two" },
      { clip_id: "clip_03", ordinal: 3, from_photo: "p3", to_photo: "p4", device_id: "walk_through", device_family: "continuous_travel", duration_s: 5, beat: "three" },
    ],
    segments: [{ ordinal: 1, clip_ids: ["clip_01", "clip_02", "clip_03"] }],
    validation: [],
  };

  test("with no edits, every join is the planner's proposal", () => {
    const model = editorModel(small, emptyEdit());
    assert.deepEqual(model.photo_order, ["p1", "p2", "p3", "p4"]);
    assert.equal(model.joins.length, 3);
    assert.deepEqual(model.joins.map((j: any) => j.source), ["planner", "planner", "planner"]);
    assert.deepEqual(model.joins.map((j: any) => j.device_id), ["whip_pan", "cloth_billow", "walk_through"]);
    assert.equal(model.dirty, false);
    assert.deepEqual(model.cost_affecting_changes, []);
  });

  test("a choice attaches to the pair it was made on", () => {
    const edit = withChoice(emptyEdit(), { fromPhoto: "p2", toPhoto: "p3", deviceId: "liquid_flood_drain" });
    const model = editorModel(small, edit);
    const join = model.joins.find((j: any) => j.key === joinKey("p2", "p3"));
    assert.equal(join.device_id, "liquid_flood_drain");
    assert.equal(join.source, "you");
    // And nothing else moved.
    assert.equal(model.joins[0].device_id, "whip_pan");
    assert.equal(model.joins[2].device_id, "walk_through");
  });

  test("**after a reorder the choice does not reattach by position**", () => {
    // Choose something for p2->p3, then move p4 up so position 2 becomes p2->p4.
    let edit = withChoice(emptyEdit(), { fromPhoto: "p2", toPhoto: "p3", deviceId: "liquid_flood_drain" });
    edit = { ...edit, photo_order: ["p1", "p2", "p4", "p3"] };
    const model = editorModel(small, edit);

    const second = model.joins[1];
    assert.equal(second.key, joinKey("p2", "p4"), "position 2 is now a different pair");
    assert.notEqual(second.device_id, "liquid_flood_drain", "the choice must NOT have followed the position");
    assert.equal(second.source, "unplanned", "the planner never costed this pair");

    // It is reported as detached — neither moved nor thrown away.
    assert.equal(model.detached.length, 1);
    assert.equal(model.detached[0].from_photo, "p2");
    assert.equal(model.detached[0].to_photo, "p3");
    assert.equal(model.detached[0].option.label, transitionOption("liquid_flood_drain").label);
  });

  test("a choice whose pair is still adjacent survives a reorder elsewhere", () => {
    let edit = withChoice(emptyEdit(), { fromPhoto: "p1", toPhoto: "p2", deviceId: "cloth_billow" });
    edit = { ...edit, photo_order: ["p1", "p2", "p4", "p3"] };
    const model = editorModel(small, edit);
    assert.deepEqual(model.detached, []);
    assert.equal(model.joins[0].device_id, "cloth_billow");
    assert.equal(model.joins[0].source, "you");
  });

  test("choosing again clears the acknowledgement, because the warnings changed", () => {
    let edit = withChoice(emptyEdit(), { fromPhoto: "p1", toPhoto: "p2", deviceId: "confetti_particles" });
    edit = withAcknowledgement(edit, { fromPhoto: "p1", toPhoto: "p2" });
    assert.equal(editorModel(small, edit).joins[0].acknowledged, true);

    edit = withChoice(edit, { fromPhoto: "p1", toPhoto: "p2", deviceId: "light_bloom" });
    assert.equal(editorModel(small, edit).joins[0].acknowledged, false, "a new choice has not been acknowledged");
  });

  test("acknowledging a join the user did not otherwise change keeps the planner's device", () => {
    const edit = withAcknowledgement(emptyEdit(), { fromPhoto: "p1", toPhoto: "p2", deviceId: "whip_pan" });
    const join = editorModel(small, edit).joins[0];
    assert.equal(join.device_id, "whip_pan");
    assert.equal(join.acknowledged, true);
  });

  test("a choice can be undone, and so can the reorder, independently", () => {
    let edit = withChoice(emptyEdit(), { fromPhoto: "p1", toPhoto: "p2", deviceId: "cloth_billow" });
    edit = { ...edit, photo_order: ["p2", "p1", "p3", "p4"] };
    edit = withoutReorder(edit);
    assert.deepEqual(editorModel(small, edit).photo_order, ["p1", "p2", "p3", "p4"]);
    assert.equal(editorModel(small, edit).joins[0].device_id, "cloth_billow", "undoing the order left the choice alone");

    edit = withoutChoice(edit, { fromPhoto: "p1", toPhoto: "p2" });
    assert.equal(editorModel(small, edit).joins[0].source, "planner");
    assert.equal(editorModel(small, edit).dirty, false);
  });

  test("a hard cut is a recorded choice, not a missing one", () => {
    const edit = withChoice(emptyEdit(), { fromPhoto: "p1", toPhoto: "p2", deviceId: null });
    const join = editorModel(small, edit).joins[0];
    assert.equal(join.device_id, null);
    assert.equal(join.source, "you");
    assert.equal(join.option.label, "A straight cut");
    assert.deepEqual(buildStoryboardEdit(editorModel(small, edit)).join_choices, [
      { from_photo: "p1", to_photo: "p2", device_id: null, acknowledged: false },
    ]);
  });

  test("both kinds of objection land on the join, labelled by where they came from", () => {
    const withAdvisory = {
      ...small,
      route: [
        { ...small.route[0], advisories: [{ rule_id: "V7", severity: "degrading", message: "no legal device was left for this join" }] },
        ...small.route.slice(1),
      ],
      validation: [{ rule_id: "V5", severity: "degrading", clip_id: "clip_01", message: "clip_01 duration over 5s must be justified", overridden: false }],
    };
    const edit = withChoice(emptyEdit(), { fromPhoto: "p1", toPhoto: "p2", deviceId: "confetti_particles" });
    const join = editorModel(withAdvisory, edit).joins[0];
    // Two facts per finding, kept apart: what it is ABOUT, and who SAID it.
    assert.deepEqual(
      join.warnings.map((w: any) => [w.rule_id, w.about, w.source]),
      [
        ["V7", "clip", "server"],
        ["V5", "clip", "server"],
        ["dissolve", "device", "local"],
      ],
    );
    assert.equal(join.needs_acknowledgement, true);
  });

  test("a finding is not shown twice when advisories and validation agree", () => {
    const duplicated = {
      ...small,
      route: [{ ...small.route[0], advisories: [{ rule_id: "V7", severity: "degrading", message: "same words" }] }, ...small.route.slice(1)],
      validation: [{ rule_id: "V7", severity: "degrading", clip_id: "clip_01", message: "same words", overridden: false }],
    };
    const join = editorModel(duplicated, emptyEdit()).joins[0];
    assert.equal(join.warnings.filter((w: any) => w.rule_id === "V7").length, 1);
  });
});

describe("the request body speaks the planner's own field names", () => {
  const small = {
    route: [
      { clip_id: "clip_01", from_photo: "p1", to_photo: "p2", device_id: "whip_pan", duration_s: 5 },
      { clip_id: "clip_02", from_photo: "p2", to_photo: "p3", device_id: "cloth_billow", duration_s: 5 },
    ],
    segments: [],
    validation: [],
  };

  test("an unchanged order is NOT sent — empty means the planner decides", () => {
    const edit = withChoice(emptyEdit(), { fromPhoto: "p1", toPhoto: "p2", deviceId: "vapour_pass" });
    const body: any = buildStoryboardEdit(editorModel(small, edit));
    assert.equal(body.photo_order, undefined, "echoing the planner's order back would pin it");
    assert.deepEqual(body.join_choices, [{ from_photo: "p1", to_photo: "p2", device_id: "vapour_pass", acknowledged: false }]);
  });

  test("a changed order is sent verbatim, as photo ids", () => {
    const body: any = buildStoryboardEdit(editorModel(small, { ...emptyEdit(), photo_order: ["p3", "p2", "p1"] }));
    assert.deepEqual(body.photo_order, ["p3", "p2", "p1"]);
    assert.equal(body.join_choices, undefined);
  });

  test("acknowledgement rides along on the choice it belongs to", () => {
    let edit = withChoice(emptyEdit(), { fromPhoto: "p1", toPhoto: "p2", deviceId: "light_bloom" });
    edit = withAcknowledgement(edit, { fromPhoto: "p1", toPhoto: "p2" });
    const body: any = buildStoryboardEdit(editorModel(small, edit));
    assert.deepEqual(body.join_choices, [{ from_photo: "p1", to_photo: "p2", device_id: "light_bloom", acknowledged: true }]);
  });

  test("a detached choice is not smuggled through", () => {
    let edit = withChoice(emptyEdit(), { fromPhoto: "p2", toPhoto: "p3", deviceId: "cloth_billow" });
    edit = { ...edit, photo_order: ["p2", "p1", "p3"] };
    const body: any = buildStoryboardEdit(editorModel(small, edit));
    assert.deepEqual(body.photo_order, ["p2", "p1", "p3"]);
    assert.equal(body.join_choices, undefined, "p2->p3 is no longer a join");
  });

  test("saving nothing is refused rather than sent as an empty edit", () => {
    assert.throws(() => buildStoryboardEdit(editorModel(small, emptyEdit())), /nothing to save/);
  });
});

// ---------------------------------------------------------------------------
// Cost honesty — AC-M2-13 and AC-M2-14 on an edited film
// ---------------------------------------------------------------------------

describe("the cost of an edited film is never invented", () => {
  test("with nothing unsaved and the server's cap, the figures are the server's and say so", () => {
    const model = editorModel(STORYBOARD, emptyEdit());
    const cost = editedCostState(STORYBOARD, model, { retryBudgetPerClip: RETRY_BUDGET.default });
    assert.equal(cost.cost_known, true);
    assert.equal(cost.basis, "server");
    assert.equal(cost.ceiling_credits, STORYBOARD.quote.ceiling_credits);
    assert.match(cost.note, /Quoted by the server/);
  });

  test("moving the cap recomputes and says the browser did it", () => {
    const model = editorModel(STORYBOARD, emptyEdit());
    const cost = editedCostState(STORYBOARD, model, { retryBudgetPerClip: 3 });
    assert.equal(cost.cost_known, true);
    assert.equal(cost.basis, "recomputed_locally");
    assert.match(cost.note, /Recalculated in the browser for a cap of 3/);
    assert.notEqual(cost.ceiling_credits, STORYBOARD.quote.ceiling_credits);
  });

  test("a reorder makes the cost unknown, and says which change did it", () => {
    const model = editorModel(STORYBOARD, { ...emptyEdit(), photo_order: movePhoto(photoOrderFromRoute(route), "asset_010", -1) });
    const cost = editedCostState(STORYBOARD, model, { retryBudgetPerClip: 2 });
    assert.equal(cost.cost_known, false);
    assert.equal(cost.basis, "unknown");
    assert.equal(cost.ceiling_credits, null, "no figure at all rather than a guess");
    assert.match(cost.note, /You changed the running order/);
    assert.match(cost.note, /Saving is free/);
    assert.match(cost.disabled_reason, /Save your changes first/);
  });

  test("a transition change alone makes the cost unknown too — a device can change a clip's length", () => {
    const edit = withChoice(emptyEdit(), { fromPhoto: "asset_001", toPhoto: "asset_002", deviceId: "confetti_particles" });
    const cost = editedCostState(STORYBOARD, editorModel(STORYBOARD, edit), { retryBudgetPerClip: 2 });
    assert.equal(cost.cost_known, false);
    assert.match(cost.note, /a transition can change how long its clip needs to be/);
  });

  test("choosing the transition the planner already proposed costs nothing extra to know", () => {
    // Same device, explicitly chosen: worth recording as the user's, but it changes
    // no duration, so the quote on screen still describes the film.
    const edit = withChoice(emptyEdit(), { fromPhoto: "asset_001", toPhoto: "asset_002", deviceId: route[0].device_id });
    const model = editorModel(STORYBOARD, edit);
    assert.equal(model.dirty, true, "there is still something to save");
    assert.deepEqual(model.cost_affecting_changes, [], "but nothing that changes the price");
    assert.equal(editedCostState(STORYBOARD, model, { retryBudgetPerClip: 2 }).cost_known, true);
  });
});

// ---------------------------------------------------------------------------
// The screen
// ---------------------------------------------------------------------------

/**
 * The same film with the planner raising nothing.
 *
 * Used wherever the test is about approval rather than about warnings: the shared
 * fixture deliberately carries four findings, and the editor holds approval until
 * each is seen — exactly as Gate B does. Testing "approval is enabled" against a
 * storyboard with unacknowledged findings would be testing the wrong thing.
 */
const CLEAN_STORYBOARD = { ...STORYBOARD, validation: [] };

describe("the storyboard editor screen", () => {
  const base = {
    storyboard: CLEAN_STORYBOARD,
    credits: FUNDED,
    waiting: false,
    saving: false,
    draft: { cap: RETRY_BUDGET.default, edit: emptyEdit() },
    onDraftChange: () => {},
    onSave: () => {},
    onApprove: () => {},
    onBack: () => {},
    onTopUp: () => {},
    onSubscribe: () => {},
  };

  test("it lists every photo in order, with a way to move each one", () => {
    const el = storyboardEditorScreen(base as any);
    const rows = el.queryAll("li.photo-row");
    assert.equal(rows.length, 24);
    assert.match(textOf(rows[0]), /asset_001/);
    // The ends do not offer a move that would wrap the film around.
    assert.equal(rows[0].query("button.up").getAttribute("disabled"), "");
    assert.equal(rows[0].query("button.down").getAttribute("disabled"), null);
    assert.equal(rows[23].query("button.down").getAttribute("disabled"), "");
  });

  test("moving a photo sends the new order, not an index", () => {
    let patched: any = null;
    const el = storyboardEditorScreen({ ...base, onDraftChange: (p: any) => (patched = p) } as any);
    el.queryAll("li.photo-row")[1].query("button.up").fire("click");
    assert.deepEqual(patched.edit.photo_order.slice(0, 3), ["asset_002", "asset_001", "asset_003"]);
  });

  test("it offers one picker per join, with all thirteen options in words", () => {
    const el = storyboardEditorScreen(base as any);
    const selects = el.queryAll("select.transition-select");
    assert.equal(selects.length, 23);
    const options = selects[0].queryAll("option");
    assert.equal(options.length, 13);
    // Not one of them shows an internal identifier.
    for (const option of options) {
      assert.doesNotMatch(textOf(option), /_/, `an option is showing a device id: ${textOf(option)}`);
    }
    assert.ok(options.some((o: any) => textOf(o) === "A straight cut"), "a hard cut must be offered");
  });

  test("the two rejected effects are in every picker, marked and still choosable", () => {
    const el = storyboardEditorScreen(base as any);
    const values = el.queryAll("select.transition-select")[0].queryAll("option").map((o: any) => o.getAttribute("value"));
    assert.ok(values.includes("confetti_particles"));
    assert.ok(values.includes("light_bloom"));
    const marked = el
      .queryAll("select.transition-select")[0]
      .queryAll("option")
      .filter((o: any) => /carries a warning/.test(textOf(o)));
    assert.equal(marked.length, 2);
    // Marked is not the same as disabled: no option is unselectable anywhere.
    for (const option of el.queryAll("option")) {
      assert.equal(option.getAttribute("disabled"), null, `${textOf(option)} must stay selectable`);
    }
  });

  test("choosing from a picker writes back the pair of photos, never the position", () => {
    let patched: any = null;
    const el = storyboardEditorScreen({ ...base, onDraftChange: (p: any) => (patched = p) } as any);
    el.queryAll("select.transition-select")[4].fire("change", { target: { value: "confetti_particles" } });
    const keys = Object.keys(patched.edit.choices);
    assert.equal(keys.length, 1);
    assert.deepEqual(patched.edit.choices[keys[0]], {
      from_photo: route[4].from_photo,
      to_photo: route[4].to_photo,
      device_id: "confetti_particles",
      acknowledged: false,
    });
  });

  test("a hard cut is chosen through the same picker and arrives as null", () => {
    let patched: any = null;
    const el = storyboardEditorScreen({ ...base, onDraftChange: (p: any) => (patched = p) } as any);
    el.queryAll("select.transition-select")[0].fire("change", { target: { value: HARD_CUT_VALUE } });
    assert.equal(patched.edit.choices[joinKey("asset_001", "asset_002")].device_id, null);
  });

  test("a rejected effect shows the loudest warning, its evidence, and one Understood", () => {
    const edit = withChoice(emptyEdit(), { fromPhoto: "asset_001", toPhoto: "asset_002", deviceId: "light_bloom" });
    const el = storyboardEditorScreen({ ...base, draft: { ...base.draft, edit } } as any);
    const row = el.queryAll("article.join-row")[0];
    const shown = textOf(row);
    assert.match(shown, /rejected four times while making the reference film/);
    assert.match(shown, /read by the eye as one picture blending into another/);
    assert.match(shown, /It is still your choice/);
    const buttons = row.queryAll("button.ack-button");
    assert.equal(buttons.length, 1, "one button, not one per warning");
    assert.equal(textOf(buttons[0]), "Understood");
    // No text box on the path through.
    assert.equal(row.queryAll("textarea").length, 0);
    assert.equal(row.query("div.join-warnings").queryAll("input").length, 0);
  });

  test("there is no acknowledge-everything button anywhere on the page", () => {
    const el = storyboardEditorScreen(base as any);
    assert.equal(el.queryAll("button.ack-all").length, 0);
  });

  test("pressing Understood records the acknowledgement against that join", () => {
    let patched: any = null;
    const edit = withChoice(emptyEdit(), { fromPhoto: "asset_003", toPhoto: "asset_004", deviceId: "confetti_particles" });
    const el = storyboardEditorScreen({ ...base, draft: { ...base.draft, edit }, onDraftChange: (p: any) => (patched = p) } as any);
    const row = el.queryAll("article.join-row").find((r: any) => r.query("button.ack-button") !== null);
    row.query("button.ack-button").fire("click");
    assert.deepEqual(patched.edit.choices[joinKey("asset_003", "asset_004")], {
      from_photo: "asset_003",
      to_photo: "asset_004",
      device_id: "confetti_particles",
      acknowledged: true,
    });
  });

  test("an acknowledged warning stays on the page with its evidence", () => {
    let edit = withChoice(emptyEdit(), { fromPhoto: "asset_001", toPhoto: "asset_002", deviceId: "light_bloom" });
    edit = withAcknowledgement(edit, { fromPhoto: "asset_001", toPhoto: "asset_002" });
    const row = storyboardEditorScreen({ ...base, draft: { ...base.draft, edit } } as any).queryAll("article.join-row")[0];
    assert.match(textOf(row), /Understood — you have seen this and kept your choice/);
    assert.match(textOf(row), /rejected four times/, "acknowledging is not dismissing");
    assert.equal(row.query("button.ack-button"), null);
  });

  test("each join shows what its transition does, what it needs, and what was measured", () => {
    const shown = textOf(storyboardEditorScreen(base as any));
    assert.match(shown, /A cloth swings past the lens/);
    assert.match(shown, /Something cloth-like visible in one of the two photos/);
    assert.match(shown, /variety is counted by family, not by option/);
    // And every option's description exists once on the page, in the reference.
    const reference = textOf(storyboardEditorScreen(base as any).query("section.reference-card"));
    for (const option of ALL_TRANSITION_OPTIONS) assert.match(reference, new RegExp(escapeRe(option.description)));
  });

  test("the screen never claims a device fits these photos", () => {
    // The catalogue states what a device NEEDS; whether the photos have it is the
    // server's answer, and a guess here would be a claim we cannot support.
    const shown = textOf(storyboardEditorScreen(base as any));
    assert.doesNotMatch(shown, /this will work|guaranteed|will look great/i);
  });

  test("it says out loud that the proposal is meant to be acceptable unedited", () => {
    const shown = textOf(storyboardEditorScreen(base as any));
    assert.match(shown, /This is a proposal, not a setting/);
    assert.match(shown, /good enough\s+to approve without touching/);
    assert.match(shown, /Nothing here costs anything/);
  });

  test("with nothing unsaved, approval names the amount and is enabled", () => {
    const el = storyboardEditorScreen(base as any);
    const approve = el.query("button.approve");
    assert.match(textOf(approve), new RegExp(`Approve and spend up to ${STORYBOARD.quote.ceiling_credits} credits`));
    assert.equal(approve.getAttribute("disabled"), null);
    // Saving has nothing to do.
    assert.equal(el.query("button.save").getAttribute("disabled"), "");
    assert.match(textOf(el), /Quoted by the server/);
  });

  test("moving the cap moves the amount on the approve button (AC-M2-13)", () => {
    const el = storyboardEditorScreen({ ...base, draft: { ...base.draft, cap: 3 } } as any);
    const atThree = quoteForRoute(route, { retryBudgetPerClip: 3, resolution: DRAFT_RESOLUTION }).ceiling_credits;
    assert.match(textOf(el.query("button.approve")), new RegExp(`spend up to ${atThree} credits`));
    assert.match(textOf(el), /Recalculated in the browser for a cap of 3/);
    assert.equal(el.queryAll("label.cap-option").length, 3);
  });

  test("with unsaved edits the cost is refused, not guessed, and approval is disabled (AC-M2-14)", () => {
    const edit = { ...emptyEdit(), photo_order: movePhoto(photoOrderFromRoute(route), "asset_005", -1) };
    const el = storyboardEditorScreen({ ...base, draft: { ...base.draft, edit } } as any);
    const approve = el.query("button.approve");
    assert.equal(textOf(approve), "Cost unknown — cannot approve yet");
    assert.equal(approve.getAttribute("disabled"), "");
    const shown = textOf(el);
    assert.match(shown, /Not costed yet/);
    assert.match(shown, /rather show you nothing than a figure we made up/);
    // No credit figure is offered at all while it is unknown.
    assert.doesNotMatch(textOf(el.query("section.quote-card")), /\d+ credits/);
    // Saving is the way out, and it is free.
    const save = el.query("button.save");
    assert.equal(save.getAttribute("disabled"), null);
    assert.match(textOf(save), /free/);
  });

  test("saving sends the planner's field names", () => {
    let sent: any = null;
    const edit = withChoice(emptyEdit(), { fromPhoto: "asset_001", toPhoto: "asset_002", deviceId: "walk_through" });
    const el = storyboardEditorScreen({ ...base, draft: { ...base.draft, edit }, onSave: (b: any) => (sent = b) } as any);
    el.query("button.save").fire("click");
    assert.deepEqual(sent, {
      join_choices: [{ from_photo: "asset_001", to_photo: "asset_002", device_id: "walk_through", acknowledged: false }],
    });
  });

  test("an unacknowledged warning holds approval and names the way through", () => {
    const edit = withChoice(emptyEdit(), { fromPhoto: "asset_001", toPhoto: "asset_002", deviceId: route[0].device_id });
    // Same device as planned, so the cost is still known — the only thing holding
    // approval is the acknowledgement, which is what this test is about.
    const withWarning = {
      ...CLEAN_STORYBOARD,
      route: [{ ...route[0], advisories: [{ rule_id: "V8", severity: "blocking", message: "an in-view morph erased every head for 0.8s in clip 11" }] }, ...route.slice(1)],
    };
    const el = storyboardEditorScreen({ ...base, storyboard: withWarning, draft: { ...base.draft, edit } } as any);
    assert.equal(el.query("button.approve").getAttribute("disabled"), "");
    const shown = textOf(el);
    assert.match(shown, /Press Understood on join 1 and approval unlocks/);
    assert.match(shown, /Nothing here stops you going ahead/);
    assert.match(shown, /erased every head for 0\.8s in clip 11/);
    assert.doesNotMatch(shown, /cannot be overridden|not allowed|not permitted/i);
  });

  test("the planner's own findings hold approval the same way a user's choice does", () => {
    // The shared fixture carries four findings on clips 3, 9 and 15 plus one about
    // the film. Nothing the user did caused them, and they still have to be seen —
    // the editor does not have a softer standard for the planner than for the user.
    const el = storyboardEditorScreen({ ...base, storyboard: STORYBOARD } as any);
    assert.equal(el.query("button.approve").getAttribute("disabled"), "");
    assert.match(textOf(el), /Press Understood on join/);
    assert.match(textOf(el), /device family must not repeat within 3 clips/);
  });

  test("a detached choice is named, and the only offer is to discard it", () => {
    let edit = withChoice(emptyEdit(), { fromPhoto: "asset_002", toPhoto: "asset_003", deviceId: "cloth_billow" });
    edit = { ...edit, photo_order: movePhoto(photoOrderFromRoute(route), "asset_003", -1) };
    const el = storyboardEditorScreen({ ...base, draft: { ...base.draft, edit } } as any);
    const card = el.query("section.detached");
    assert.ok(card !== null, "a detached choice must be surfaced");
    const shown = textOf(card);
    assert.match(shown, /asset_002 → asset_003/);
    assert.match(shown, /It has not been moved to a different join and it has not been thrown away/);
    assert.match(shown, /Discard this choice/);
  });

  test("an unfunded account is offered the shortfall rather than a dead button", () => {
    const el = storyboardEditorScreen({ ...base, credits: { settled: 40, available: 40, subscription: { active: true } } } as any);
    assert.equal(el.query("button.approve").getAttribute("disabled"), "");
    assert.ok(el.query("section.paywall-panel") !== null);
  });

  test("while a save is in flight the buttons say so instead of double-firing", () => {
    const edit = withChoice(emptyEdit(), { fromPhoto: "asset_001", toPhoto: "asset_002", deviceId: "walk_through" });
    const el = storyboardEditorScreen({ ...base, saving: true, draft: { ...base.draft, edit } } as any);
    assert.equal(textOf(el.query("button.save")), "Saving…");
    assert.equal(el.query("button.save").getAttribute("disabled"), "");
  });

  test("before the route exists it waits, and says the wait is free", () => {
    const el = storyboardEditorScreen({ ...base, storyboard: null } as any);
    assert.match(textOf(el), /this costs nothing/);
    assert.equal(el.queryAll("select.transition-select").length, 0);
  });
});

describe("Gate B offers the way in", () => {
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

  test("with an editor wired, the beat table offers to open it", () => {
    let opened = false;
    const el = gateBScreen({ ...base, onEdit: () => (opened = true) } as any);
    const button = el.query("button.edit-storyboard");
    assert.ok(button !== null);
    assert.match(textOf(el.query("section.editor-entry")), /move the photos into your own order/);
    button.fire("click");
    assert.equal(opened, true);
  });

  test("without one, no button is offered that would do nothing", () => {
    assert.equal(gateBScreen(base as any).query("button.edit-storyboard"), null);
  });
});

// ---------------------------------------------------------------------------
// The API seam
// ---------------------------------------------------------------------------

describe("the save call goes through the generated seam", () => {
  test("editStoryboard is PUT on the storyboard path, generated from the contract", async () => {
    const { OPERATIONS_BY_ID } = await import("../src/api/generated/spec.js");
    const op: any = OPERATIONS_BY_ID.editStoryboard;
    assert.ok(op !== undefined, "the endpoint is in openapi.yaml");
    assert.equal(op.method, "PUT");
    assert.equal(op.path, "/projects/{projectId}/storyboard");
    // PUT rather than POST because POST on that path is `approveStoryboard`, and an
    // edit is not an approval: saving is free and reversible, approving commits
    // credits. Idempotent, so PUT is also the honest verb.
    assert.equal(OPERATIONS_BY_ID.approveStoryboard.method, "POST");
    assert.equal(OPERATIONS_BY_ID.approveStoryboard.path, op.path);
  });

  test("the client method funnels through request, so auth and error mapping are shared", async () => {
    const { PfsClient } = await import("../src/api/generated/client.js");
    const calls: any[] = [];
    const client: any = new PfsClient();
    client.request = (id: string, args: any) => (calls.push([id, args]), Promise.resolve({ route: [] }));
    await client.editStoryboard({ projectId: "p1", body: { photo_order: ["a", "b"] } });
    assert.deepEqual(calls, [["editStoryboard", { projectId: "p1", body: { photo_order: ["a", "b"] } }]]);
  });

  test("saving is on the free side of the paywall boundary", async () => {
    const { PAYWALL_FREE_OPERATIONS, PAYWALL_PAID_OPERATIONS, paywallCoverage } = await import("../src/api/adapter.js");
    assert.ok(PAYWALL_FREE_OPERATIONS.includes("editStoryboard"), "saving generates nothing, so it is free");
    assert.ok(!PAYWALL_PAID_OPERATIONS.includes("editStoryboard"));
    const { OPERATIONS } = await import("../src/api/generated/spec.js");
    const coverage: any = paywallCoverage(OPERATIONS.map((op: any) => op.operationId));
    assert.deepEqual(coverage.missing, [], "every operation is classified");
    assert.deepEqual(coverage.unknown, [], "and none of the classifications is a phantom");
  });
});

// ---------------------------------------------------------------------------
// AC-M2-17 over real HTTP, against the mock
// ---------------------------------------------------------------------------

describe("AC-M2-17 end to end: getStoryboard -> edit -> getStoryboard", () => {
  let ctx: { client: any; close: () => Promise<void> };

  before(async () => {
    const { createServer } = await import("../mock/server.js");
    const { PfsClient } = await import("../src/api/generated/client.js");
    const { server } = createServer({ scenario: "happy" });
    // Port 0, not 8787: `workerd` owns 8787 on this machine and crediting a foreign
    // server's replies to our mock has cost real time before (`docs/HANDOFF.md` §3).
    await new Promise<void>((resolve) => server.listen(0, "127.0.0.1", resolve));
    const { port } = server.address() as AddressInfo;
    ctx = {
      client: new PfsClient({ baseUrl: `http://127.0.0.1:${port}/api/v1`, token: "test-token" }),
      close: () => new Promise<void>((resolve) => server.close(() => resolve())),
    };
  });
  after(() => ctx.close());

  async function toGateB() {
    const { buildCurationDecision } = await import("../src/domain/curation.js");
    const project: any = await ctx.client.createProject({ body: { name: "Film", rights_attested: true } });
    await ctx.client.addAssets({ projectId: project.id, body: { drive_folder_id: "drive_folder_abc" } });
    await ctx.client.getCuration({ projectId: project.id });
    await ctx.client.approveCuration({ projectId: project.id, body: buildCurationDecision({}) });
    const storyboard: any = await ctx.client.getStoryboard({ projectId: project.id });
    return { project, storyboard };
  }

  test("the user's order and transition come back from a fresh getStoryboard", async () => {
    const { project, storyboard } = await toGateB();

    const planned = photoOrderFromRoute(storyboard.route);
    let edit = { ...emptyEdit(), photo_order: movePhoto(planned, planned[3], -1) };
    const model0 = editorModel(storyboard, edit);
    // Choose a hard cut on the first join of the reordered film.
    edit = withChoice(edit, { fromPhoto: model0.joins[0].from_photo, toPhoto: model0.joins[0].to_photo, deviceId: null });

    const body = buildStoryboardEdit(editorModel(storyboard, edit));
    const saved: any = await ctx.client.editStoryboard({ projectId: project.id, body });
    assert.deepEqual(photoOrderFromRoute(saved.route), body.photo_order, "the response already carries the user's order");

    // The point of AC-M2-17: a *fresh* read returns the user's route, not a re-plan.
    const again: any = await ctx.client.getStoryboard({ projectId: project.id });
    assert.deepEqual(photoOrderFromRoute(again.route), body.photo_order);
    assert.equal(again.route[0].device_id, null, "the hard cut the user chose");
    assert.equal(again.route[0].chosen_by_user, true);
    // And it is quoted again, so the cost stops being unknown.
    const model1 = editorModel(again, emptyEdit());
    assert.equal(model1.dirty, false);
    assert.equal(editedCostState(again, model1, { retryBudgetPerClip: 2 }).cost_known, true);
  });

  test("a choice a rule objects to is honoured, and comes back carrying the objection", async () => {
    const { project, storyboard } = await toGateB();
    // Join 2 rather than any join: the fixture's own findings sit on clips 3, 9 and
    // 15, and this test is about the objection the *choice* attracts.
    const join = editorModel(storyboard, emptyEdit()).joins[1];

    const edit = withChoice(emptyEdit(), { fromPhoto: join.from_photo, toPhoto: join.to_photo, deviceId: "confetti_particles" });
    const saved: any = await ctx.client.editStoryboard({
      projectId: project.id,
      body: buildStoryboardEdit(editorModel(storyboard, edit)),
    });

    const clip = saved.route.find((c: any) => c.from_photo === join.from_photo && c.to_photo === join.to_photo);
    assert.equal(clip.device_id, "confetti_particles", "the user's choice was honoured, not overruled");
    assert.equal(clip.advisories.length, 1);
    assert.equal(clip.advisories[0].overridden, false, "not yet acknowledged");
    assert.match(clip.advisories[0].message, /reads as a cross-fade/);

    // The objection to the clip sits next to the notes about the transition, and
    // each one says which it is. The device notes here are the section's own
    // authored line (server) and this page's dissolve measurement (local).
    const model = editorModel(saved, emptyEdit());
    const edited = model.joins.find((j: any) => j.key === joinKey(join.from_photo, join.to_photo));
    assert.deepEqual(edited.warnings.map((w: any) => [w.about, w.source]), [
      ["clip", "server"],
      ["device", "server"],
      ["device", "local"],
    ]);
    assert.equal(edited.needs_acknowledgement, true, "an objection about the clip asks for one Understood");
  });

  test("acknowledging it comes back overridden — the same choice, now seen", async () => {
    const { project, storyboard } = await toGateB();
    const join = editorModel(storyboard, emptyEdit()).joins[1];

    let edit = withChoice(emptyEdit(), { fromPhoto: join.from_photo, toPhoto: join.to_photo, deviceId: "light_bloom" });
    edit = withAcknowledgement(edit, { fromPhoto: join.from_photo, toPhoto: join.to_photo });
    const saved: any = await ctx.client.editStoryboard({
      projectId: project.id,
      body: buildStoryboardEdit(editorModel(storyboard, edit)),
    });

    const clip = saved.route.find((c: any) => c.from_photo === join.from_photo && c.to_photo === join.to_photo);
    assert.equal(clip.device_id, "light_bloom");
    assert.equal(clip.advisories[0].overridden, true);
    // The join the user acknowledged no longer asks for anything. Other joins may
    // still carry the planner's own findings, which are not this one's business.
    const edited = editorModel(saved, emptyEdit()).joins.find((j: any) => j.key === joinKey(join.from_photo, join.to_photo));
    assert.equal(edited.needs_acknowledgement, false, "an overridden advisory does not ask again");
    assert.ok(edited.warnings.length > 0, "and it is still shown — acknowledging is not dismissing");
  });

  test("editing does not approve anything — the project stays at the gate and nothing is charged", async () => {
    const { project, storyboard } = await toGateB();
    const before: any = await ctx.client.getCredits();

    const planned = photoOrderFromRoute(storyboard.route);
    await ctx.client.editStoryboard({
      projectId: project.id,
      body: { photo_order: movePhoto(planned, planned[1], +1) },
    });

    const projects: any = await ctx.client.listProjects();
    assert.equal(projects.find((p: any) => p.id === project.id).status, "awaiting_gate_b");
    const after: any = await ctx.client.getCredits();
    assert.equal(after.settled, before.settled, "saving costs nothing");
    assert.equal(after.open_reservations ?? 0, before.open_reservations ?? 0, "and reserves nothing");
  });

  test("a photo_order that is not a permutation is refused, never repaired", async () => {
    const { ValidationFailedError } = await import("../src/api/generated/client.js");
    const { project, storyboard } = await toGateB();
    const planned = photoOrderFromRoute(storyboard.route);

    // The dangerous one: an omission would silently drop a photo the user still has
    // selected out of their film. `openapi.yaml` requires 422 rather than a repair.
    await assert.rejects(
      () => ctx.client.editStoryboard({ projectId: project.id, body: { photo_order: planned.slice(0, 4) } }),
      (err: any) => err instanceof ValidationFailedError && /omits 20 selected photo/.test(err.violations[0].message),
    );
    await assert.rejects(
      () => ctx.client.editStoryboard({ projectId: project.id, body: { photo_order: [...planned, planned[0]] } }),
      (err: any) => err instanceof ValidationFailedError && /repeats a photo/.test(err.violations[0].message),
    );
    await assert.rejects(
      () => ctx.client.editStoryboard({ projectId: project.id, body: { photo_order: [...planned.slice(1), "asset_999"] } }),
      (err: any) => err instanceof ValidationFailedError && /not in the selection/.test(err.violations[0].message),
    );

    // And the route is untouched by any of the three refusals.
    const after: any = await ctx.client.getStoryboard({ projectId: project.id });
    assert.deepEqual(photoOrderFromRoute(after.route), planned);
  });

  test("the client always sends a full permutation, so the UI cannot trip that rule", () => {
    // `buildStoryboardEdit` sends `model.photo_order`, which is every photo in the
    // route — a reorder moves a photo, it never removes one. Removal is Gate A's job.
    const model = editorModel(STORYBOARD, { ...emptyEdit(), photo_order: movePhoto(photoOrderFromRoute(route), "asset_010", -1) });
    const body: any = buildStoryboardEdit(model);
    assert.equal(body.photo_order.length, photoOrderFromRoute(route).length);
    assert.deepEqual([...body.photo_order].sort(), [...photoOrderFromRoute(route)].sort());
  });

  test("the mock refuses a choice whose photos are not adjacent, rather than guessing", async () => {
    const { ValidationFailedError } = await import("../src/api/generated/client.js");
    const { project, storyboard } = await toGateB();
    const planned = photoOrderFromRoute(storyboard.route);

    await assert.rejects(
      () =>
        ctx.client.editStoryboard({
          projectId: project.id,
          body: { photo_order: planned, join_choices: [{ from_photo: planned[0], to_photo: planned[5], device_id: "whip_pan", acknowledged: false }] },
        }),
      (err: any) => err instanceof ValidationFailedError && /not next to each other/.test(err.violations[0].message),
    );
  });
});

/** Escape a description for use in a RegExp. */
function escapeRe(value: string) {
  return value.replace(/[.*+?^${}()|[\]\\]/g, "\\$&");
}
