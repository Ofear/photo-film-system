/**
 * The two human gates, as an explicit state machine.
 *
 * A job pauses at `awaiting_gate_a` (curated photo set) and `awaiting_gate_b`
 * (storyboard + quote) — *potentially for days* (`openapi.yaml` preamble), so
 * the app is always resuming rather than continuing, and every screen has to be
 * reachable from a cold load of the project's status alone. That is why this
 * machine takes a status and returns a screen, instead of the app tracking where
 * the user "is".
 *
 * Both gates are rejectable (AC-M2-12): reject on Gate A returns the project to
 * `ingesting`, on Gate B to `planning`, and neither costs credits, because no
 * reservation exists until Gate B is approved.
 */

/** From `Project.status` in `openapi.yaml`. */
export const PROJECT_STATES = [
  "created",
  "ingesting",
  "awaiting_gate_a",
  "planning",
  "awaiting_gate_b",
  "generating",
  "complete",
  "failed",
];

/**
 * The gate actions and where each one lands. Data, not branches, so a
 * transition the design forbids is absent rather than merely untested.
 *
 * @type {Record<string, {from: string, to: string, costs_credits: boolean, gate: "A"|"B", label: string}>}
 */
export const GATE_TRANSITIONS = {
  approveGateA: {
    from: "awaiting_gate_a",
    to: "planning",
    costs_credits: false,
    gate: "A",
    label: "Approve this set and plan the film",
  },
  rejectGateA: {
    from: "awaiting_gate_a",
    to: "ingesting",
    costs_credits: false,
    gate: "A",
    label: "Ask for a different set",
  },
  approveGateB: {
    from: "awaiting_gate_b",
    to: "generating",
    costs_credits: true,
    gate: "B",
    label: "Approve and start generating",
  },
  rejectGateB: {
    from: "awaiting_gate_b",
    to: "planning",
    costs_credits: false,
    gate: "B",
    label: "Ask for a different route",
  },
};

/** @param {string} status @param {string} action */
export function canTransition(status, action) {
  const t = GATE_TRANSITIONS[action];
  return t !== undefined && t.from === status;
}

/**
 * Apply a gate action. Throws on an illegal transition rather than silently
 * no-op'ing: a gate that appears to have been approved but was not is the kind
 * of bug that ends with an unattended film (`CLAUDE.md` rule 8).
 *
 * @param {string} status
 * @param {string} action
 * @param {{reason?: string, retryBudgetPerClip?: number}} [args]
 */
export function applyGate(status, action, args = {}) {
  const t = GATE_TRANSITIONS[action];
  if (t === undefined) throw new Error(`unknown gate action: ${action}`);
  if (t.from !== status) {
    throw new Error(`cannot ${action} from status "${status}" — Gate ${t.gate} requires "${t.from}"`);
  }
  if (action === "approveGateB" && args.retryBudgetPerClip === undefined) {
    // `docs/06 §5.2 ①`: the cap is the user's protection and must be chosen
    // explicitly rather than defaulted silently.
    throw new Error("approveGateB requires an explicitly chosen retry_budget_per_clip");
  }
  return {
    status: t.to,
    gate: t.gate,
    costs_credits: t.costs_credits,
    reason: args.reason ?? null,
    retry_budget_per_clip: action === "approveGateB" ? args.retryBudgetPerClip : null,
  };
}

/**
 * Which screen a project status resolves to. The router calls only this, so
 * deep-linking and resuming after days use the same path as clicking through.
 *
 * @param {{status?: string}} project
 */
export function screenForProject(project) {
  switch (project?.status) {
    case "created":
      return { screen: "upload", waiting: false };
    case "ingesting":
      return { screen: "upload", waiting: true };
    case "awaiting_gate_a":
      return { screen: "gate-a", waiting: false };
    case "planning":
      return { screen: "gate-b", waiting: true };
    case "awaiting_gate_b":
      return { screen: "gate-b", waiting: false };
    case "generating":
      return { screen: "progress", waiting: true };
    case "complete":
      return { screen: "delivery", waiting: false };
    case "failed":
      return { screen: "progress", waiting: false };
    default:
      return { screen: "projects", waiting: false };
  }
}

/**
 * The step ribbon shown on every screen. `free` is rendered as a label so the
 * paywall reads as a boundary the user can see coming rather than a wall they
 * hit (`docs/06 §5.0`).
 */
export const JOURNEY = [
  { screen: "upload", title: "Photos", free: true },
  { screen: "gate-a", title: "Gate A · curation", free: true },
  { screen: "gate-b", title: "Gate B · storyboard", free: true },
  { screen: "progress", title: "Generation", free: false },
  { screen: "delivery", title: "Delivery", free: false },
];

/**
 * Where the paywall sits in the ribbon: after Gate B, and the label says so.
 * Free access ends *exactly* at Gate B approval (AC-M2-06b).
 */
export const PAYWALL_AFTER_SCREEN = "gate-b";
