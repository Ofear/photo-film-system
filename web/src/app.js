/**
 * The app controller: one state object, one render pass, no framework.
 *
 * The routing rule is the important part. `screenForProject` maps a *project
 * status* to a screen, and the app calls only that — it never tracks "where the
 * user is". A job pauses at a gate for days (`openapi.yaml` preamble), so the
 * normal case is resuming, and a reload must land on the right screen from the
 * server's state alone.
 *
 * Loaded as a plain ES module from `index.html`. There is no bundler here (npm is
 * unreachable — see web/README.md), which is why every import below is a real
 * relative path to a real `.js` file.
 */

import { render, h } from "./ui/dom.js";
import { errorBanner } from "./ui/components.js";
import { PfsClient, PaymentRequiredError, ApiError } from "./api/generated/client.js";
import { CONTRACT_VERSION } from "./api/generated/spec.js";
import { resolveApiConfig, persistApiConfig, describeApiTarget } from "./api/config.js";
import { screenForProject } from "./domain/gates.js";
import { explainPaywall } from "./domain/paywall.js";
import { uploadScreen } from "./ui/screens/upload.js";
import { gateAScreen } from "./ui/screens/gate-a.js";
import { gateBScreen } from "./ui/screens/gate-b.js";
import { storyboardEditorScreen } from "./ui/screens/storyboard-editor.js";
import { emptyEdit } from "./domain/storyboard-edit.js";
import { progressScreen } from "./ui/screens/progress.js";
import { deliveryScreen } from "./ui/screens/delivery.js";
import { billingScreen } from "./ui/screens/billing.js";

/**
 * Which server this page talks to. Resolved once, from the URL, storage or an injection — the app
 * is no longer nailed to whatever origin served it, so the same build drives the mock or the real
 * `src/pfs_api/`. See `api/config.js` for the order, and the header for what it resolved to.
 */
const apiConfig = persistApiConfig(
  resolveApiConfig({
    search: globalThis.location?.search ?? "",
    storage: globalThis.localStorage ?? null,
    globals: globalThis,
  }),
  globalThis.localStorage ?? null,
);

const client = new PfsClient({
  baseUrl: apiConfig.baseUrl,
  // Still a getter: a token pasted into storage mid-session applies to the next request.
  token: () => globalThis.localStorage?.getItem("pfs.token") ?? apiConfig.token,
});

/** Everything the screens read. Drafts live here so a re-render never loses typing. */
const state = {
  screen: "upload",
  project: null,
  curation: null,
  storyboard: null,
  job: null,
  escalations: [],
  renditions: [],
  credits: null,
  ledger: [],
  waiting: false,
  error: null,
  paywall: null,
  polling: null,
  drafts: {
    upload: { name: "Rosh Hashana 2026", attested: false, driveFolderId: "", files: [] },
    gateA: { include: new Set(), exclude: new Set(), overrides: {}, rejectReason: "" },
    gateB: { cap: 2, overrides: {}, rejectReason: "" },
    // The storyboard editor's two edits, kept as a draft like every other typed
    // input so a re-render never loses them. The attempt cap is deliberately NOT
    // here: it lives in `gateB` and both screens read that one value, because it is
    // one film with one cap and two copies would disagree the moment either moved.
    storyboard: { edit: emptyEdit() },
  },
  savingStoryboard: false,
};

/** Run an API call, turning a 402 into the paywall panel rather than an error. */
async function attempt(fn) {
  state.error = null;
  try {
    const result = await fn();
    state.paywall = null;
    return { ok: true, result };
  } catch (err) {
    if (err instanceof PaymentRequiredError) {
      // A designed boundary, not a failure: no error banner, just the offer.
      state.paywall = explainPaywall(err.body);
    } else {
      state.error = err;
      if (!(err instanceof ApiError)) console.error(err);
    }
    return { ok: false, error: err };
  } finally {
    await refreshCredits();
    draw();
  }
}

async function refreshCredits() {
  try {
    state.credits = await client.getCredits();
    state.ledger = await client.getLedger({ query: { limit: 100 } });
  } catch {
    // The billing panel simply shows nothing rather than blocking a screen.
  }
}

// ---------------------------------------------------------------------------
// Actions
// ---------------------------------------------------------------------------

const actions = {
  async createProject() {
    const d = state.drafts.upload;
    const r = await attempt(() => client.createProject({ body: { name: d.name.trim(), rights_attested: d.attested } }));
    if (r.ok) {
      state.project = r.result;
      state.screen = "upload";
      draw();
    }
  },

  async uploadFiles() {
    const d = state.drafts.upload;
    state.waiting = true;
    draw();
    const r = await attempt(() => client.addAssets({ projectId: state.project.id, files: d.files }));
    d.files = [];
    if (r.ok) await actions.reloadProject();
    state.waiting = false;
    draw();
  },

  async attachDrive() {
    const d = state.drafts.upload;
    state.waiting = true;
    draw();
    const r = await attempt(() => client.addAssets({ projectId: state.project.id, body: { drive_folder_id: d.driveFolderId.trim() } }));
    if (r.ok) await actions.reloadProject();
    state.waiting = false;
    draw();
  },

  async reloadProject() {
    if (state.project === null) return;
    const r = await attempt(() => client.listProjects());
    if (r.ok) state.project = r.result.find((p) => p.id === state.project.id) ?? state.project;
  },

  async openCuration() {
    state.screen = "gate-a";
    state.waiting = true;
    draw();
    const r = await attempt(() => client.getCuration({ projectId: state.project.id }));
    if (r.ok) state.curation = r.result;
    await actions.reloadProject();
    state.waiting = false;
    draw();
  },

  async decideGateA(body) {
    const r = await attempt(() => client.approveCuration({ projectId: state.project.id, body }));
    if (!r.ok) return;
    state.drafts.gateA = { include: new Set(), exclude: new Set(), overrides: {}, rejectReason: "" };
    state.curation = null;
    await actions.reloadProject();
    // Rejection returns to `ingesting`; approval moves on to planning.
    if (body.reject === true) {
      state.screen = "upload";
    } else {
      await actions.openStoryboard();
    }
    draw();
  },

  async openStoryboard() {
    state.screen = "gate-b";
    state.waiting = true;
    draw();
    const r = await attempt(() => client.getStoryboard({ projectId: state.project.id }));
    if (r.ok) state.storyboard = r.result;
    await actions.reloadProject();
    state.waiting = false;
    draw();
  },

  /** Open the editor. Free, and it reads the storyboard already in hand. */
  async openStoryboardEditor() {
    state.screen = "storyboard-editor";
    if (state.storyboard === null) {
      await actions.openStoryboard();
      state.screen = "storyboard-editor";
    }
    draw();
  },

  /**
   * Save the user's order and transitions.
   *
   * The response is a `Storyboard`, so the screen re-renders from the server's own
   * re-planned answer rather than from what the browser hoped it did — which is what
   * makes `getStoryboard` → edit → `getStoryboard` return the user's route
   * (`AC-M2-17`) rather than the browser's guess at it. The local edit is cleared on
   * success for the same reason: whatever the user asked for is now in the route the
   * server sent back, and keeping a duplicate copy of it would leave the screen
   * showing unsaved changes that are already saved.
   */
  async saveStoryboard(body) {
    state.savingStoryboard = true;
    draw();
    const r = await attempt(() => client.editStoryboard({ projectId: state.project.id, body }));
    state.savingStoryboard = false;
    if (r.ok) {
      state.storyboard = r.result;
      state.drafts.storyboard.edit = emptyEdit();
    }
    draw();
  },

  async decideGateB(body, quote) {
    const r = await attempt(() => client.approveStoryboard({ projectId: state.project.id, body }));
    if (!r.ok) return; // a 402 has already become the paywall panel
    if (body.reject === true) {
      state.storyboard = null;
      state.drafts.gateB.rejectReason = "";
      await actions.openStoryboard(); // re-planning, which is free
      return;
    }
    state.storyboard.retry_budget_per_clip = body.retry_budget_per_clip;
    state.storyboard.approved_ceiling_credits = quote?.ceiling_credits ?? null;
    const job = await attempt(() => client.createJob({ body: { project_id: state.project.id, draft: true } }));
    if (!job.ok) return;
    state.job = job.result;
    state.screen = "progress";
    startPolling();
    draw();
  },

  async regenerate(clipId, body) {
    const r = await attempt(() => client.regenerateClip({ jobId: state.job.id, clipId, body }));
    if (r.ok) {
      await pollOnce();
      startPolling();
    }
  },

  /**
   * Accept a flawed clip, or drop it. Both are free and both are real server
   * calls — the job un-pauses on the server's say-so, not the browser's.
   */
  async resolveEscalation(clipId, body) {
    const r = await attempt(() => client.resolveEscalation({ jobId: state.job.id, clipId, body }));
    if (r.ok) {
      await pollOnce();
      startPolling();
    }
  },

  async cancelJob() {
    await attempt(() => client.cancelJob({ jobId: state.job.id }));
    stopPolling();
    await pollOnce();
  },

  async openDelivery() {
    state.screen = "delivery";
    const r = await attempt(() => client.listRenders({ jobId: state.job.id }));
    if (r.ok) state.renditions = r.result;
    draw();
  },

  async openBilling() {
    state.screen = "billing";
    await refreshCredits();
    draw();
  },

  /** Mock-only controls, so the paywall path is walkable in a browser. */
  async topUp(credits) {
    await fetch(`/__mock/top-up?credits=${credits}`, { method: "GET" });
    state.paywall = null;
    await refreshCredits();
    draw();
  },
  async subscribe() {
    await fetch("/__mock/subscribe", { method: "GET" });
    state.paywall = null;
    await refreshCredits();
    draw();
  },
};

// ---------------------------------------------------------------------------
// Polling
// ---------------------------------------------------------------------------

async function pollOnce() {
  if (state.job === null) return;
  const r = await attempt(() => client.getJob({ jobId: state.job.id }));
  if (!r.ok) return;
  state.job = r.result;
  if (state.job.progress?.clips_escalated > 0 || state.job.paused_reason === "awaiting_input") {
    const esc = await attempt(() => client.listEscalations({ jobId: state.job.id }));
    if (esc.ok) state.escalations = esc.result;
  } else {
    state.escalations = [];
  }
  if (state.job.status === "complete") {
    const renders = await attempt(() => client.listRenders({ jobId: state.job.id }));
    if (renders.ok) state.renditions = renders.result;
    stopPolling();
  }
  if (["cancelled", "failed"].includes(state.job.status)) stopPolling();
  draw();
}

function startPolling() {
  stopPolling();
  state.polling = setInterval(pollOnce, 900);
}

function stopPolling() {
  if (state.polling !== null) clearInterval(state.polling);
  state.polling = null;
}

// ---------------------------------------------------------------------------
// Render
// ---------------------------------------------------------------------------

function patch(key, patchObj) {
  Object.assign(state.drafts[key], patchObj);
  draw();
}

function currentScreen() {
  switch (state.screen) {
    case "gate-a":
      return gateAScreen({
        curation: state.curation,
        waiting: state.waiting,
        draft: state.drafts.gateA,
        onDraftChange: (p) => patch("gateA", p),
        onApprove: (body) => actions.decideGateA(body),
        onReject: (body) => actions.decideGateA(body),
      });

    case "gate-b":
      return gateBScreen({
        storyboard: state.storyboard,
        credits: state.credits,
        project: state.project,
        waiting: state.waiting,
        draft: state.drafts.gateB,
        onDraftChange: (p) => patch("gateB", p),
        onEdit: () => actions.openStoryboardEditor(),
        onApprove: (body, quote) => actions.decideGateB(body, quote),
        onReject: (body) => actions.decideGateB(body),
        onTopUp: actions.topUp,
        onSubscribe: actions.subscribe,
      });

    case "storyboard-editor":
      return storyboardEditorScreen({
        storyboard: state.storyboard,
        credits: state.credits,
        waiting: state.waiting,
        saving: state.savingStoryboard,
        // One cap, read from Gate B's draft; only the edit itself is the editor's own.
        draft: { cap: state.drafts.gateB.cap, edit: state.drafts.storyboard.edit },
        onDraftChange: (p) => {
          if (p.cap !== undefined) patch("gateB", { cap: p.cap });
          if (p.edit !== undefined) patch("storyboard", { edit: p.edit });
        },
        onSave: (body) => actions.saveStoryboard(body),
        onApprove: (body, quote) => actions.decideGateB(body, quote),
        onBack: () => {
          state.screen = "gate-b";
          draw();
        },
        onTopUp: actions.topUp,
        onSubscribe: actions.subscribe,
      });

    case "progress":
      return state.job === null
        ? h("p.muted", { text: "No job running." })
        : progressScreen({
            job: state.job,
            storyboard: state.storyboard,
            escalations: state.escalations,
            credits: state.credits,
            paywall: state.paywall,
            onRegenerate: actions.regenerate,
            onResolveEscalation: actions.resolveEscalation,
            onCancel: actions.cancelJob,
            onTopUp: actions.topUp,
            onSubscribe: actions.subscribe,
            onViewDelivery: actions.openDelivery,
          });

    case "delivery":
      return deliveryScreen({
        job: state.job,
        renditions: state.renditions,
        onBackToProgress: () => {
          state.screen = "progress";
          draw();
        },
      });

    case "billing":
      return billingScreen({ credits: state.credits, ledger: state.ledger, onTopUp: actions.topUp, onSubscribe: actions.subscribe });

    default:
      return uploadScreen({
        project: state.project,
        waiting: state.waiting,
        draft: state.drafts.upload,
        onDraftChange: (p) => patch("upload", p),
        onCreate: actions.createProject,
        onUploadFiles: actions.uploadFiles,
        onAttachDrive: actions.attachDrive,
        onContinue: actions.openCuration,
      });
  }
}

function header() {
  const balance = state.credits === null ? "—" : `${state.credits.available}`;
  return h("header.app-header", null, [
    // The API target is printed, not logged. A page pointed at the wrong server looks exactly
    // like a working one until the data is wrong, and that mistake has already cost this project
    // a session (`docs/HANDOFF.md` §3, the port-8787 trap).
    h("div.brand", null, [
      h("strong", { text: "Photo Film System" }),
      h("span.muted", { text: `contract v${CONTRACT_VERSION}` }),
      h("span.muted.api-target", { text: describeApiTarget(apiConfig), title: describeApiTarget(apiConfig) }),
    ]),
    h("div.header-right", null, [
      state.project === null ? null : h("span.project-name", { text: state.project.name }),
      h("button.ghost.small", { text: `${balance} credits`, onclick: actions.openBilling }),
      state.screen === "billing" && state.project !== null
        ? h("button.ghost.small", { text: "Back to the film", onclick: () => resumeFromProject() })
        : null,
    ]),
  ]);
}

/**
 * Pick up the running job from `Project.current_job_id` (AC-M2-16).
 *
 * This is the whole reason that field was added. It replaces a `localStorage` map
 * of project -> job, which was server state in the wrong place: lost on a device
 * switch, and unshareable with a colleague reviewing the same project.
 */
async function resumeJob() {
  const jobId = state.project?.current_job_id;
  if (jobId === undefined || jobId === null || jobId === "") return;
  const job = await attempt(() => client.getJob({ jobId }));
  if (!job.ok) return;
  state.job = job.result;
  // The storyboard carries the beat lines the progress tiles show, and after a
  // reload nothing else has it.
  if (state.storyboard === null) {
    const sb = await attempt(() => client.getStoryboard({ projectId: state.project.id }));
    if (sb.ok) state.storyboard = sb.result;
  }
  if (state.job.progress?.clips_escalated > 0 || state.job.paused_reason === "awaiting_input") {
    const esc = await attempt(() => client.listEscalations({ jobId }));
    if (esc.ok) state.escalations = esc.result;
  }
  if (state.job.status === "complete") {
    const renders = await attempt(() => client.listRenders({ jobId }));
    if (renders.ok) state.renditions = renders.result;
  } else if (!["cancelled", "failed"].includes(state.job.status)) {
    startPolling();
  }
}

/** Land on the screen the project's *status* implies — the resume path. */
function resumeFromProject() {
  const { screen, waiting } = screenForProject(state.project ?? {});
  state.screen = screen;
  state.waiting = waiting;
  draw();
  if (screen === "gate-a" && state.curation === null) actions.openCuration();
  if (screen === "gate-b" && state.storyboard === null) actions.openStoryboard();
}

function draw() {
  render(document.getElementById("app"), header(), state.error === null ? null : errorBanner(state.error), currentScreen());
}

// ---------------------------------------------------------------------------
// Start
// ---------------------------------------------------------------------------

async function start() {
  await refreshCredits();
  const projects = await attempt(() => client.listProjects());
  if (projects.ok && projects.result.length > 0) {
    // Resume the most recent project from the server's state alone — no
    // client-side memory of where the user was or which job is running.
    state.project = projects.result[projects.result.length - 1];
    await resumeJob();
    resumeFromProject();
    return;
  }
  draw();
}

start();
