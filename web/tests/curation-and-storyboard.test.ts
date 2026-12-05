/**
 * Gate A's explained flags and Gate B's beat table.
 *
 * The assertions that matter most here are the ones about *words*: that a policy
 * reason reaches the screen unchanged, and that a missing reason is reported as
 * missing rather than filled in with a plausible guess. An override the user
 * cannot understand is not a knowing act.
 */

import { test, describe } from "node:test";
import assert from "node:assert/strict";
import { explainFlag, curationView, assetView, buildCurationDecision } from "../src/domain/curation.js";
import {
  beatTable,
  storyboardApprovalState,
  buildStoryboardDecision,
  isOverridable,
  occluderSummary,
  STATIC_RULES,
  isAcknowledged,
  DEFERRED_RULES,
} from "../src/domain/storyboard.js";
import { buildRoute, buildSegments, buildValidation, buildAssets } from "../mock/fixtures.js";

describe("Gate A — every flag is explained in the engine's own words", () => {
  test("the reason text is rendered verbatim, never re-derived from rule_id", () => {
    const reason = "excluded - appears to be a memorial ceremony";
    const f = explainFlag({ rule_id: "memorial", severity: "blocking", reason, auto_excluded: true });
    assert.equal(f.reason, reason);
    assert.equal(f.display_reason, reason);
    assert.equal(f.reason_missing, false);
  });

  test("surrounding whitespace is trimmed but the wording is untouched", () => {
    assert.equal(explainFlag({ reason: "  the tone reads as somber rather than celebratory  " }).reason, "the tone reads as somber rather than celebratory");
  });

  test("a flag with no reason says so instead of inventing an explanation", () => {
    const f = explainFlag({ rule_id: "competitor_brands", severity: "blocking" });
    assert.equal(f.reason, "");
    assert.equal(f.reason_missing, true);
    assert.match(f.display_reason, /sent no explanation/);
    assert.match(f.display_reason, /Do not override without checking the photo yourself/);
    // The rule id is named, so the user has something to look up.
    assert.match(f.display_reason, /competitor_brands/);
  });

  test("flags sort worst-first so a blocking reason is never below a cosmetic one", () => {
    const a = assetView({
      policy_flags: [
        { rule_id: "c", severity: "cosmetic", reason: "cosmetic thing" },
        { rule_id: "b", severity: "blocking", reason: "blocking thing" },
        { rule_id: "d", severity: "degrading", reason: "degrading thing" },
      ],
    });
    assert.deepEqual(a.flags.map((f: any) => f.severity), ["blocking", "degrading", "cosmetic"]);
    assert.equal(a.worst_severity, "blocking");
    assert.match(a.summary, /^blocking thing/);
  });

  test("a project that chose a pack gets exclusions with actionable wording", () => {
    const view = curationView(buildAssets("dairyco-brand"));
    assert.equal(view.selected_count, 24);
    assert.ok(view.excluded_count >= 8);
    const memorial = view.excluded.find((a: any) => a.id === "asset_139");
    assert.equal(memorial.flags[0].reason, "appears to be a memorial ceremony");
    // Excluded for quality rather than policy: no flags, so no override needed.
    assert.ok(view.excluded_without_policy.some((a: any) => a.id === "asset_201"));
    // And the one flag with no reason text is surfaced as unexplained.
    assert.deepEqual(view.unexplained.map((a: any) => a.id), ["asset_203"]);
  });

  test("only policy-flagged exclusions are offered as overrides", () => {
    const view = curationView(buildAssets("dairyco-brand"));
    assert.ok(view.overridable.every((a: any) => a.blocking_flags.length > 0));
    assert.ok(!view.overridable.some((a: any) => a.id === "asset_201"));
  });

  test("the DEFAULT pack flags nothing — those photos are simply in the set", () => {
    // `PolicyPack` now ships with no exclusion topics and no content bans. The old
    // defaults made one client's brand rules platform law for everyone.
    const view = curationView(buildAssets("default"));
    assert.equal(view.excluded.filter((a: any) => a.flags.length > 0).length, 0, "no policy flags under the default pack");
    assert.deepEqual(view.overridable, [], "nothing needs overriding, because nothing was refused");
    assert.deepEqual(view.unexplained, []);
    // The photos a preset would have caught are selected, un-flagged, and visible
    // to the human at Gate A like any other photo.
    const memorial = view.selected.find((a: any) => a.id === "asset_139");
    assert.ok(memorial !== undefined, "the memorial photo is in the set, not hidden");
    assert.deepEqual(memorial.flags, []);
    // Quality/near-duplicate exclusions still happen — those are not content rules.
    assert.ok(view.excluded_without_policy.length > 0);
  });

  test("an empty curation response does not throw", () => {
    const v = curationView({});
    assert.equal(v.selected_count, 0);
    assert.equal(v.excluded_count, 0);
  });
});

describe("Gate A decision body", () => {
  test("an override with no justification is complete — the tick is the answer", () => {
    // `gate_a.override_unjustified` no longer exists. An empty justification means
    // "understood"; the actor and timestamp are what make it attributable.
    const body = buildCurationDecision({ overrides: [{ asset_id: "a1", rule_id: "memorial", justification: "" }] });
    assert.deepEqual(body.overrides, [{ asset_id: "a1", rule_id: "memorial", justification: "" }]);
  });

  test("a missing or whitespace justification normalises to empty rather than throwing", () => {
    for (const justification of [undefined, "", "   ", "\n"]) {
      const body = buildCurationDecision({ overrides: [{ asset_id: "a1", rule_id: "memorial", justification } as any] });
      assert.equal(body.overrides[0].justification, "", JSON.stringify(justification));
    }
  });

  test("a justified override is sent with its wording preserved", () => {
    const body = buildCurationDecision({
      overrides: [{ asset_id: "a1", rule_id: "memorial", justification: "this is the founders' anniversary, not a memorial" }],
    });
    assert.equal(body.overrides[0].justification, "this is the founders' anniversary, not a memorial");
    assert.equal(body.reject, false);
  });

  test("rejecting requires a reason, because re-curation acts on it", () => {
    assert.throws(() => buildCurationDecision({ reject: true }), /requires a reason/);
    assert.deepEqual(buildCurationDecision({ reject: true, reason: "more candids" }), { reject: true, reason: "more candids" });
  });

  test("include/exclude lists are only sent when non-empty", () => {
    assert.deepEqual(buildCurationDecision({}), { reject: false });
    assert.deepEqual(buildCurationDecision({ includeAssetIds: ["a"] }), { reject: false, include_asset_ids: ["a"] });
  });
});

describe("Gate B — the beat table", () => {
  const route = buildRoute();
  const storyboard = { route, segments: buildSegments(route), validation: buildValidation(route) };
  const table = beatTable(storyboard);

  test("the 23-clip route groups into its 4 segments with nothing orphaned", () => {
    assert.equal(table.total_clips, 23);
    assert.equal(table.segments.length, 4);
    assert.deepEqual(table.segments.map((s: any) => s.clips.length), [6, 6, 6, 5]);
    assert.deepEqual(table.orphans, [], "a clip missing from every segment would vanish from the table");
    assert.equal(table.clips.length, 23);
  });

  test("every clip carries the fields the screen renders — none is derived here", () => {
    for (const clip of table.clips) {
      assert.ok(clip.beat && clip.beat.length > 0, `${clip.clip_id} needs a beat line`);
      assert.ok(clip.compiled_prompt.length > 0, `${clip.clip_id} needs its compiled prompt`);
      assert.ok(clip.duration_s > 0);
      assert.ok(clip.device_family);
      assert.ok(["body", "opener", "end_card", "hard_cut"].includes(clip.role));
    }
  });

  test("a multi-clip segment is marked as chaining — clip N depends on N-1's last frame", () => {
    assert.ok(table.segments.every((s: any) => s.chains));
  });

  test("V10 and V11 are absent, and the table says why rather than hiding it", () => {
    assert.deepEqual(table.deferred_rules, ["V10", "V11"]);
    assert.match(table.deferred_rules_note, /resolved first frame/);
    assert.match(table.deferred_rules_note, /Gate B cannot promise/);
    // No deferred rule may appear as a Gate B finding.
    const shown = table.clips.flatMap((c: any) => c.violations.map((v: any) => v.rule_id));
    assert.ok(!shown.some((r: string) => DEFERRED_RULES.includes(r)));
  });

  test("validation attaches by clip_id, not by reading the message", () => {
    const clip15 = table.clips.find((c: any) => c.clip_id === "clip_15");
    assert.equal(clip15.violations.length, 1);
    assert.equal(clip15.violations[0].rule_id, "V7");
    assert.equal(clip15.violations[0].overridable, true);
    const clip03 = table.clips.find((c: any) => c.clip_id === "clip_03");
    assert.equal(clip03.violations[0].rule_id, "V5");
    // The V7 message mentions clip_14 as well; it must not land there.
    const clip14 = table.clips.find((c: any) => c.clip_id === "clip_14");
    assert.deepEqual(clip14.violations, []);
  });

  test("clip_id wins even when the message names a different clip first", () => {
    // The exact case the old substring join got wrong, now inverted so route order
    // and message order both disagree with clip_id. Only clip_id is authoritative.
    const sb = {
      route,
      segments: buildSegments(route),
      validation: [{ rule_id: "V7", severity: "degrading", clip_id: "clip_20", message: "clip_02 and clip_05 are the comparison points", overridden: false }],
    };
    const t = beatTable(sb);
    assert.equal(t.clips.find((c: any) => c.clip_id === "clip_20").violations.length, 1);
    assert.deepEqual(t.clips.find((c: any) => c.clip_id === "clip_02").violations, []);
    assert.deepEqual(t.clips.find((c: any) => c.clip_id === "clip_05").violations, []);
  });

  test("a finding with no clip_id is film-level, shown but not pinned to a row", () => {
    assert.equal(table.film_level.length, 1);
    assert.match(table.film_level[0].message, /covers 34% of the film/);
    assert.equal(table.film_level[0].clip_id, undefined);
    // And it is not silently attached to some clip instead.
    assert.ok(!table.clips.some((c: any) => c.violations.some((v: any) => /covers 34%/.test(v.message))));
  });

  test("a finding naming a clip this route does not contain stays film-level, not dropped", () => {
    const sb = {
      route,
      segments: buildSegments(route),
      validation: [{ rule_id: "V5", severity: "blocking", clip_id: "clip_99", message: "clip_99 is too long", overridden: false }],
    };
    const t = beatTable(sb);
    assert.equal(t.film_level.length, 1);
    // A blocking finding must still block, wherever it belongs.
    assert.equal(storyboardApprovalState(t).can_approve, false);
  });

  test("the occluder is summarised in the plan's own structural words", () => {
    const clip02 = table.clips.find((c: any) => c.clip_id === "clip_02");
    assert.match(clip02.occluder_summary, /cloth/);
    assert.match(clip02.occluder_summary, /white coat/);
    assert.match(clip02.occluder_summary, /bright/);
    assert.equal(occluderSummary(null), null);
  });

  test("total generated duration is the sum of the clips, not the finished runtime", () => {
    assert.equal(table.total_duration_s, route.reduce((t, c) => t + c.duration_s, 0));
  });
});

describe("Gate B approval gating", () => {
  const route = buildRoute();
  const base = { route, segments: buildSegments(route), validation: [] };

  test("no blocking violations: approval is allowed", () => {
    const s = storyboardApprovalState(beatTable(base));
    assert.equal(s.can_approve, true);
    assert.deepEqual(s.blocked_by, []);
  });

  test("every rule V1-V12 is overridable — nothing is a dead end", () => {
    assert.equal(STATIC_RULES.length, 12);
    for (const rule of STATIC_RULES) assert.equal(isOverridable(rule), true, rule);
    // Including the eight that used to be called invariants.
    for (const rule of ["V1", "V2", "V3", "V4", "V6", "V8", "V10", "V11"]) {
      assert.equal(isOverridable(rule), true, `${rule} used to be un-overridable`);
    }
  });

  test("a rule id this build has never heard of is still the human's decision", () => {
    // An unknown id must not fall through to "no" — that would reintroduce a dead
    // end for any rule the pipeline adds before the UI knows about it.
    assert.equal(isOverridable("V99"), true);
    assert.equal(isOverridable(""), true);
    assert.equal(isOverridable(undefined as any), true);
  });

  test("any blocking rule can be cleared with a written reason", () => {
    for (const rule of STATIC_RULES) {
      const sb = { ...base, validation: [{ rule_id: rule, severity: "blocking", clip_id: "clip_09", message: `clip_09 tripped ${rule}`, overridden: false }] };
      const table = beatTable(sb);
      assert.equal(storyboardApprovalState(table).can_approve, false, `${rule} should hold approval until acknowledged`);
      assert.equal(
        storyboardApprovalState(table, { [rule]: "I have looked at it and it is what I want" }).can_approve,
        true,
        `${rule} should be clearable — there is no dead end any more`,
      );
    }
  });

  test("a blocking rule holds approval, and the message names the way forward", () => {
    const sb = { ...base, validation: [{ rule_id: "V7", severity: "blocking", message: "clip_05 repeats a family", overridden: false }] };
    const table = beatTable(sb);
    const held = storyboardApprovalState(table);
    assert.equal(held.can_approve, false);
    // The copy must offer the action, not the refusal.
    assert.match(held.why, /You can go ahead with any of them/);
    assert.match(held.why, /press Understood/);
    // A blunt guard against refusal language creeping back into this copy.
    for (const word of [/cannot/i, /not allowed/i, /forbidden/i, /must reject/i]) {
      assert.doesNotMatch(held.why, word, `refusal language: ${word}`);
    }
    assert.deepEqual(held.needs_acknowledgement, ["V7"]);
    // Acknowledging with no note at all is enough.
    assert.equal(storyboardApprovalState(table, { V7: "" }).can_approve, true);
    // And a note is still accepted.
    assert.equal(storyboardApprovalState(table, { V7: "the repeat is intentional" }).can_approve, true);
  });

  test("V6 — the old speech invariant — is now clearable like any other finding", () => {
    // This test used to assert the opposite. `NEVER_FABRICATE_SPEECH` is gone from
    // PlatformInvariants: V6 still measures speech in a prompt and reports it with
    // the evidence, and a human decides.
    const sb = { ...base, validation: [{ rule_id: "V6", severity: "blocking", clip_id: "clip_05", message: "clip_05 action describes speech", overridden: false }] };
    const table = beatTable(sb);
    assert.equal(storyboardApprovalState(table).can_approve, false, "still worth raising");
    assert.equal(storyboardApprovalState(table, { V6: "she is singing along, and she agreed to it" }).can_approve, true);
  });

  test("acknowledgement is the KEY being present, not what is in it", () => {
    // The inversion: an empty value is the "Understood" answer, so every one of
    // these clears approval. This test asserted the exact opposite before.
    const sb = { ...base, validation: [{ rule_id: "V6", severity: "blocking", clip_id: "clip_05", message: "x", overridden: false }] };
    const table = beatTable(sb);
    for (const value of ["", " ", "\t", "\n  ", "a real note"]) {
      assert.equal(storyboardApprovalState(table, { V6: value }).can_approve, true, JSON.stringify(value));
    }
    // Only an absent key leaves it outstanding.
    assert.equal(storyboardApprovalState(table, {}).can_approve, false);
    assert.equal(storyboardApprovalState(table, { V7: "" }).can_approve, false, "a different rule does not count");
  });

  test("nothing is acknowledged by default", () => {
    const sb = { ...base, validation: [{ rule_id: "V6", severity: "blocking", clip_id: "clip_05", message: "x", overridden: false }] };
    const table = beatTable(sb);
    assert.equal(storyboardApprovalState(table).can_approve, false);
    assert.equal(isAcknowledged({}, "V6"), false);
    assert.equal(isAcknowledged({ V6: "" }, "V6"), true);
    assert.equal(isAcknowledged(undefined as any, "V6"), false);
  });

  test("a violation already overridden by the server does not block again", () => {
    const sb = { ...base, validation: [{ rule_id: "V7", severity: "blocking", message: "clip_05 x", overridden: true }] };
    assert.equal(storyboardApprovalState(beatTable(sb)).can_approve, true);
  });

  test("degrading violations inform but do not block", () => {
    const sb = { ...base, validation: [{ rule_id: "V5", severity: "degrading", message: "clip_03 too long", overridden: false }] };
    assert.equal(storyboardApprovalState(beatTable(sb)).can_approve, true);
  });
});

describe("Gate B decision body", () => {
  test("approval sends the cap and the ceiling the user actually saw", () => {
    const body = buildStoryboardDecision({ retryBudgetPerClip: 2, acceptCeilingCredits: 246 });
    assert.deepEqual(body, { reject: false, retry_budget_per_clip: 2, accept_ceiling_credits: 246 });
  });

  test("approval without a cap or without an agreed ceiling is refused", () => {
    assert.throws(() => buildStoryboardDecision({ acceptCeilingCredits: 246 }), /explicit retry_budget_per_clip/);
    assert.throws(() => buildStoryboardDecision({ retryBudgetPerClip: 2 }), /a figure they saw/);
  });

  test("any rule's override is sent, because none is refused", () => {
    const body = buildStoryboardDecision({
      retryBudgetPerClip: 2,
      acceptCeilingCredits: 1,
      overrides: { V6: "she is singing along", V1: "the light wash is the look I want" },
    });
    assert.deepEqual(body.overrides, { V6: "she is singing along", V1: "the light wash is the look I want" });
  });

  test("an acknowledgement with no note IS sent, as an empty value", () => {
    const body = buildStoryboardDecision({
      retryBudgetPerClip: 2,
      acceptCeilingCredits: 1,
      overrides: { V6: "  deliberate  ", V7: "   ", V1: "" },
    });
    // The inversion that matters: dropping blanks would silently discard the
    // user's acknowledgement and leave approval stuck on the server.
    assert.deepEqual(body.overrides, { V6: "deliberate", V7: "", V1: "" });
  });

  test("every acknowledged rule reaches the wire, noted or not", () => {
    const body = buildStoryboardDecision({
      retryBudgetPerClip: 2,
      acceptCeilingCredits: 1,
      overrides: { V7: "intentional repeat", V9: "   " },
    });
    assert.deepEqual(body.overrides, { V7: "intentional repeat", V9: "" });
    assert.deepEqual(Object.keys(body.overrides).sort(), ["V7", "V9"]);
  });

  test("rejection needs a reason and sends no cap", () => {
    assert.throws(() => buildStoryboardDecision({ reject: true }), /requires a reason/);
    assert.deepEqual(buildStoryboardDecision({ reject: true, reason: "different route please" }), {
      reject: true,
      reason: "different route please",
    });
  });
});
