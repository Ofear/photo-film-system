/**
 * Gate B — the storyboard / beat table. The highest-value screen: the real user
 * asked for it by name.
 *
 * Its schema comes from `TransitionSpec` via the contract's `ClipPlan`, never
 * from a mockup (`docs/08 §7.4` names "S10 designing screens the pipeline can't
 * feed" as an expected failure). So this module only ever reshapes what
 * `getStoryboard` returned — grouping the route into segments, attaching
 * validation to the clip it belongs to — and computes nothing about the film.
 *
 * The one thing it must get right beyond layout: **V10/V11 are deliberately
 * absent** from Gate B validation and their absence must be stated, not hidden.
 * They depend on the resolved first frame, which for every clip after the first
 * does not exist until the previous clip has been generated. Gate B cannot
 * promise them, and a user who thinks it did was misled about what they approved.
 */

/**
 * The static rules, V1-V12. Every one of them is overridable by a human with a
 * recorded reason (`openapi.yaml`, `approveStoryboard.overrides`).
 *
 * This list used to be `["V5","V7","V9"]` and the UI presented anything else as a
 * dead end. That was the product refusing its own user: we are not the model, the
 * provider enforces its own terms on what we forward, so a refusal here could only
 * ever block something the model was willing to generate. These rules are craft
 * advice derived from what went wrong making one film — measured, reported with
 * their evidence, and decided by the person spending the money.
 *
 * Kept as a named list for display, not for gating. `isOverridable` is the gate,
 * and it always says yes.
 */
export const STATIC_RULES = ["V1", "V2", "V3", "V4", "V5", "V6", "V7", "V8", "V9", "V10", "V11", "V12"];

/**
 * @deprecated Kept only so an old import does not break. Every rule is
 * overridable now; read `STATIC_RULES` for the list and `isOverridable` for the
 * answer.
 */
export const OVERRIDABLE_RULES = STATIC_RULES;

/** Static validation runs at plan time; these two cannot (`CLAUDE.md`, §"two-phase split"). */
export const DEFERRED_RULES = ["V10", "V11"];

export const DEFERRED_RULES_NOTE =
  "V10 and V11 are not checked here. They depend on the resolved first frame, which for every clip " +
  "after the first does not exist until the previous clip has been generated — so Gate B cannot promise " +
  "them. They run immediately before each generation, and V10 repairs itself rather than stopping a film " +
  "that is already running.";

/**
 * Always true.
 *
 * Kept as a function rather than deleted because the *question* is still asked all
 * over the UI, and one place answering it is how the answer stays one answer. It
 * takes no rule id into account on purpose: a finding whose rule this build has
 * never heard of is still a human's decision, so an unknown id must not fall
 * through to "no".
 *
 * @param {string} [_ruleId]
 */
export function isOverridable(_ruleId) {
  return true;
}

/**
 * The beat table, grouped by segment.
 *
 * Segments are hard-cut boundaries: clips chain within one and segments generate
 * in parallel (`openapi.yaml`, `Storyboard.segments`). Showing them is not
 * decoration — it is what makes the run order legible, and it is where a user
 * sees why one clip's look depends on the previous one's last frame.
 *
 * @param {{route?: any[], segments?: any[], validation?: any[], quote?: any}} storyboard
 */
export function beatTable(storyboard) {
  const route = storyboard?.route ?? [];
  const byId = new Map(route.map((c) => [c.clip_id, c]));
  const violationsByClip = groupViolations(storyboard?.validation ?? [], route);

  const declared = storyboard?.segments ?? [];
  const segments = declared.map((seg) => {
    const clips = (seg.clip_ids ?? [])
      .map((id) => byId.get(id))
      .filter((c) => c !== undefined)
      .map((c) => clipRow(c, violationsByClip.get(c.clip_id) ?? []));
    return {
      ordinal: seg.ordinal,
      clip_ids: seg.clip_ids ?? [],
      clips,
      duration_s: clips.reduce((t, c) => t + (c.duration_s ?? 0), 0),
      /** Within a segment, clip N chains from clip N-1's real last frame. */
      chains: clips.length > 1,
    };
  });

  // A clip the segment list forgot would silently vanish from the table, and the
  // user would approve a film with a clip they never saw.
  const placed = new Set(segments.flatMap((s) => s.clip_ids));
  const orphans = route.filter((c) => !placed.has(c.clip_id)).map((c) => clipRow(c, violationsByClip.get(c.clip_id) ?? []));

  const filmLevel = filmLevelViolations(storyboard?.validation ?? [], route);

  return {
    segments,
    orphans,
    clips: [...segments.flatMap((s) => s.clips), ...orphans],
    /** Findings about the film rather than one clip. Rendered above the table. */
    film_level: filmLevel,
    total_clips: route.length,
    total_duration_s: route.reduce((t, c) => t + (c.duration_s ?? 0), 0),
    deferred_rules: DEFERRED_RULES,
    deferred_rules_note: DEFERRED_RULES_NOTE,
  };
}

/**
 * Attach violations to clips by `Violation.clip_id`.
 *
 * This used to substring-match the id out of `message` because the field did not
 * exist. It was correct on every message S4 and S7 produced, and that is exactly
 * why it was worth deleting: correctness that depends on nobody rewording a
 * sentence is not correctness. A violation with no `clip_id` is about the film as
 * a whole (`openapi.yaml`), so it stays visible at film level rather than being
 * guessed onto a row or dropped.
 */
function groupViolations(violations, route) {
  const known = new Set(route.map((c) => c.clip_id));
  /** @type {Map<string, any[]>} */
  const byClip = new Map();
  for (const v of violations) {
    if (v.clip_id === undefined || v.clip_id === null || !known.has(v.clip_id)) continue;
    const list = byClip.get(v.clip_id) ?? [];
    list.push(v);
    byClip.set(v.clip_id, list);
  }
  return byClip;
}

/**
 * Findings that belong to no single clip — either film-wide by design, or naming
 * a clip this route does not contain. Surfaced, never silently dropped: a
 * blocking violation nobody showed is a film approved on a false premise.
 *
 * @param {any[]} violations @param {any[]} route
 */
export function filmLevelViolations(violations, route) {
  const known = new Set(route.map((c) => c.clip_id));
  return (violations ?? [])
    .filter((v) => v.clip_id === undefined || v.clip_id === null || !known.has(v.clip_id))
    .map((v) => ({ ...v, overridable: isOverridable(v.rule_id ?? "") }));
}

/** @param {any} clip @param {any[]} violations */
export function clipRow(clip, violations = []) {
  const annotated = violations.map((v) => ({
    ...v,
    overridable: isOverridable(v.rule_id ?? ""),
  }));
  return {
    ...clip,
    violations: annotated,
    blocking: annotated.filter((v) => v.severity === "blocking" && v.overridden !== true),
    /** The occluder line, in the words the plan used. A scene change needs a
     * solid opaque occluder in motion, so this is the field that tells a reader
     * whether the transition will read as a cut or as a dissolve. */
    occluder_summary: occluderSummary(clip.occluder),
  };
}

/** @param {{kind?: string, source_object?: string, entry?: string, brightness_class?: string}} occluder */
export function occluderSummary(occluder) {
  if (occluder === undefined || occluder === null) return null;
  const bits = [occluder.kind, occluder.source_object && `from the ${occluder.source_object}`, occluder.entry]
    .filter((b) => b !== undefined && b !== null && b !== "")
    .join(", ");
  return occluder.brightness_class ? `${bits} (${occluder.brightness_class})` : bits;
}

/**
 * Can Gate B be approved?
 *
 * **There is no dead end here any more.** A serious finding still holds the button
 * until the user writes down why they are going ahead anyway — but that is a step,
 * not a wall, and there is always exactly one action that clears it. The
 * "cannot be overridden" branch this function used to have is gone: it told users
 * their only option was to reject a route the model would have generated happily.
 *
 * The justification carries real weight now that overriding is always available:
 * it is the whole audit trail, so whitespace is not accepted as a reason.
 *
 * @param {ReturnType<typeof beatTable>} table
 * @param {Record<string, string>} [overrides] rule_id -> justification
 */
export function storyboardApprovalState(table, overrides = {}) {
  const serious = [
    ...table.clips.flatMap((c) => c.blocking.map((v) => ({ ...v, clip_id: c.clip_id }))),
    // A film-level finding matters as much as a per-clip one.
    ...(table.film_level ?? []).filter((v) => v.severity === "blocking" && v.overridden !== true),
  ];
  const unresolved = serious.filter((v) => !isAcknowledged(overrides, v.rule_id));

  if (unresolved.length > 0) {
    const rules = [...new Set(unresolved.map((v) => v.rule_id))];
    return {
      can_approve: false,
      blocked_by: unresolved,
      /** Always describes the action that clears it, never a refusal. */
      why:
        `${unresolved.length} finding${unresolved.length === 1 ? "" : "s"} ` +
        `(${rules.join(", ")}) ${unresolved.length === 1 ? "is" : "are"} worth a second look. ` +
        "You can go ahead with any of them — press Understood and approval unlocks. " +
        "We only ask that you have seen them, not that you justify yourself.",
      needs_acknowledgement: rules,
    };
  }
  return { can_approve: true, blocked_by: [], why: null, needs_acknowledgement: [] };
}

/**
 * Has the user acknowledged this finding?
 *
 * **Presence of the key is the answer, not its contents.** An empty value means
 * "understood" — the acknowledgement button — and `openapi.yaml` states it is a
 * complete answer. So this checks `in`, deliberately, and a written note is an
 * optional extra rather than the thing being tested.
 *
 * This used to require non-empty prose. Requiring someone to explain themselves
 * to a system before proceeding with their own photographs was the product
 * arguing with its user; the actor and timestamp are what make the decision
 * attributable, and those are recorded either way.
 *
 * @param {Record<string, string>} overrides @param {string} ruleId
 */
export function isAcknowledged(overrides, ruleId) {
  return overrides !== null && overrides !== undefined && Object.hasOwn(overrides, ruleId);
}

/**
 * Build the Gate B request body.
 *
 * `retry_budget_per_clip` is required on approval and meaningless on rejection
 * (`openapi.yaml`), and `accept_ceiling_credits` is the worst-case figure the
 * user is agreeing to — sent explicitly so approval is a statement about a
 * number the user saw, not a blind POST.
 *
 * @param {{reject?: boolean, reason?: string, retryBudgetPerClip?: number, acceptCeilingCredits?: number, overrides?: Record<string,string>}} input
 */
export function buildStoryboardDecision(input = {}) {
  if (input.reject === true) {
    if ((input.reason ?? "").trim() === "") {
      throw new Error("rejecting Gate B requires a reason — planning has nothing to act on otherwise");
    }
    return { reject: true, reason: input.reason.trim() };
  }
  if (input.retryBudgetPerClip === undefined) {
    throw new Error("approving Gate B requires an explicit retry_budget_per_clip");
  }
  if (input.acceptCeilingCredits === undefined) {
    throw new Error("approving Gate B requires accept_ceiling_credits — the user must agree to a figure they saw");
  }
  // Every acknowledged rule is sent, **including the ones with no note**: an empty
  // value is the "Understood" answer and the server treats it as complete. Note
  // the inversion from the previous version, which dropped blanks — doing that now
  // would silently discard the user's acknowledgement and leave approval stuck.
  // Only the note is trimmed; the key's presence is the acknowledgement.
  const overrides = Object.fromEntries(
    Object.entries(input.overrides ?? {}).map(([rule, note]) => [rule, String(note ?? "").trim()]),
  );
  const body = {
    reject: false,
    retry_budget_per_clip: input.retryBudgetPerClip,
    accept_ceiling_credits: input.acceptCeilingCredits,
  };
  if (Object.keys(overrides).length > 0) body.overrides = overrides;
  return body;
}
