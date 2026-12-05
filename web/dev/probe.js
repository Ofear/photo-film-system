/**
 * Drive the whole flow against **either** server and print every request with the response it
 * actually returned. This is the evidence generator: the mock and `src/pfs_api/` were built
 * independently from the same `openapi.yaml`, and the only way to know where they differ is to
 * send the same requests to both and read the answers.
 *
 *   node web/dev/probe.js --base http://127.0.0.1:8099/api/v1 --token dev-token
 *   node web/dev/probe.js --base http://127.0.0.1:8788/api/v1 --token any-token
 *   node web/dev/probe.js --base ... --project prj_000001   # reuse a seeded project
 *
 * It uses the same generated client the browser uses, so a difference it reports is a difference
 * the app would hit. Nothing here is a test: it makes no assertions and never fails a build. Add
 * `--json` for a machine-diffable dump.
 */

import { PfsClient, ApiError } from "../src/api/generated/client.js";
import { buildCurationDecision } from "../src/domain/curation.js";
import { buildStoryboardDecision } from "../src/domain/storyboard.js";
import { quoteForGateB } from "../src/api/adapter.js";

const argv = process.argv.slice(2);
function arg(name, fallback) {
  const i = argv.indexOf(`--${name}`);
  return i === -1 ? fallback : argv[i + 1];
}
const FLAG = (name) => argv.includes(`--${name}`);

const base = arg("base", "http://127.0.0.1:8099/api/v1");
const token = arg("token", "dev-token");
const existingProject = arg("project", null);
const asJson = FLAG("json");

const client = new PfsClient({ baseUrl: base, token });
const log = [];

/** Run one operation, record what came back, never throw. */
async function step(label, fn) {
  const started = Date.now();
  try {
    const value = await fn();
    // The generated client does not surface the status on success, so "2xx" is what is known
    // here — writing 200 would be inventing a number (addAssets and createJob answer 202).
    log.push({ label, ok: true, status: "2xx", ms: Date.now() - started, body: value });
    if (!asJson) console.log(`  ok   ${label}\n       ${preview(value)}`);
    return value;
  } catch (err) {
    const status = err instanceof ApiError ? err.status : 0;
    const body = err instanceof ApiError ? err.body : String(err.message ?? err);
    log.push({ label, ok: false, status, ms: Date.now() - started, body });
    if (!asJson) console.log(`  FAIL ${label}  -> HTTP ${status}\n       ${preview(body)}`);
    return null;
  }
}

function preview(value) {
  const text = typeof value === "string" ? value : JSON.stringify(value);
  if (text === undefined) return "(no body)";
  return text.length > 300 ? `${text.slice(0, 300)}...` : text;
}

/** The route's photos in order: every `from_photo`, plus the last clip's `to_photo`. */
function photoOrder(route) {
  if (route.length === 0) return [];
  return [...route.map((c) => c.from_photo), route[route.length - 1].to_photo];
}

function safeParse(text) {
  try {
    return JSON.parse(text);
  } catch {
    return text;
  }
}

function say(heading) {
  if (!asJson) console.log(`\n${heading}`);
}

/** A one-pixel PNG, so the multipart upload carries a real file rather than a text blob. */
const PNG = Buffer.from(
  "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8z8DwHwAFAAH/q842iQAAAABJRU5ErkJggg==",
  "base64",
);

say(`probing ${base}`);

say("-- 0. is anyone home, and is it who we think --");
const rootRes = await fetch(base.replace(/\/api\/v1$/, "/openapi.json")).catch((e) => e);
if (asJson) {
  /* --json is a machine dump: the preamble would corrupt it */
} else if (rootRes instanceof Error) {
  console.log(`  no /openapi.json (${rootRes.message}) - consistent with the Node mock`);
} else {
  console.log(`  /openapi.json -> HTTP ${rootRes.status}, server: ${rootRes.headers.get("server")}`);
}
const unauth = await fetch(`${base}/projects`).catch((e) => e);
if (!(unauth instanceof Error)) {
  const text = await unauth.text();
  log.push({ label: "unauthenticated GET /projects", ok: false, status: unauth.status, body: safeParse(text) });
  if (!asJson) console.log(`  unauthenticated GET /projects -> HTTP ${unauth.status}: ${preview(text)}`);
}

say("-- 1. projects --");
let project = existingProject === null ? null : { id: existingProject };
if (project === null) {
  await step("createProject (rights_attested=false, expect a refusal)", () =>
    client.createProject({ body: { name: "probe: no attestation", rights_attested: false } }),
  );
  project = await step("createProject", () =>
    client.createProject({ body: { name: "probe project", rights_attested: true, target_runtime_s: 165 } }),
  );
}
await step("listProjects", () => client.listProjects());

if (project !== null) {
  say("-- 2. assets --");
  await step("addAssets (json / drive folder)", () =>
    client.addAssets({ projectId: project.id, body: { drive_folder_id: "drive_folder_probe" } }),
  );
  await step("addAssets (multipart, 2 files)", () =>
    client.addAssets({
      projectId: project.id,
      files: [new File([PNG], "one.png", { type: "image/png" }), new File([PNG], "two.png", { type: "image/png" })],
    }),
  );

  say("-- 3. Gate A --");
  const curation = await step("getCuration", () => client.getCuration({ projectId: project.id }));
  await step("approveCuration (the app's own body: buildCurationDecision({}))", () =>
    client.approveCuration({ projectId: project.id, body: buildCurationDecision({}) }),
  );
  if (curation !== null) {
    if (!asJson) console.log(
      `       selected=${curation.selected?.length ?? "?"} excluded=${curation.excluded?.length ?? "?"} ` +
        `keys=${Object.keys(curation).join(",")}`,
    );
  }

  say("-- 4. Gate B --");
  const storyboard = await step("getStoryboard", () => client.getStoryboard({ projectId: project.id }));
  if (storyboard !== null) {
    if (!asJson) console.log(`       route=${storyboard.route?.length} segments=${storyboard.segments?.length} keys=${Object.keys(storyboard).join(",")}`);
    if (!asJson) console.log(`       quote=${JSON.stringify(storyboard.quote)}`);
    // The contract calls this `route`, not `clips`; the app reads `storyboard.route`.
    const ids = photoOrder(storyboard.route ?? []);
    const order = ids.length > 1 ? [ids[1], ids[0], ...ids.slice(2)] : ids;
    await step("editStoryboard (swap the first two photos)", () =>
      client.editStoryboard({ projectId: project.id, body: { photo_order: order } }),
    );
    const firstJoin = storyboard.route?.[0];
    if (firstJoin !== undefined) {
      await step("editStoryboard (pick a device for the first join)", () =>
        client.editStoryboard({
          projectId: project.id,
          body: { join_choices: [{ from_photo: firstJoin.from_photo, to_photo: firstJoin.to_photo, device_id: "whip_pan" }] },
        }),
      );
    }
    await step("editStoryboard (a device that does not exist, expect a refusal)", () =>
      client.editStoryboard({ projectId: project.id, body: { join_choices: [{ from_photo: "nope", to_photo: "nope", device_id: "nope" }] } }),
    );
  }

  say("-- 5. the paywall --");
  const credits = await step("getCredits", () => client.getCredits());
  if (credits !== null && !asJson) console.log(`       ${JSON.stringify(credits)}`);
  await step("getLedger", () => client.getLedger({ query: { limit: 5 } }));
  let ceiling = null;
  if (storyboard !== null) {
    const quote = quoteForGateB(storyboard, { retryBudgetPerClip: 2 });
    ceiling = quote.ceiling_credits;
    if (!asJson) console.log(`       adapter quote: expected=${quote.expected_credits} ceiling=${quote.ceiling_credits} basis=${quote.basis ?? "-"}`);
  }
  await step(`approveStoryboard (the app's own body, retry_budget=2, ceiling=${ceiling})`, () =>
    client.approveStoryboard({
      projectId: project.id,
      body: buildStoryboardDecision({ retryBudgetPerClip: 2, acceptCeilingCredits: ceiling }),
    }),
  );

  say("-- 6. the job --");
  const job = await step("createJob", () => client.createJob({ body: { project_id: project.id, draft: false } }));
  if (job !== null) {
    await step("getJob", () => client.getJob({ jobId: job.id }));
    await step("listEscalations", () => client.listEscalations({ jobId: job.id }));
    await step("listRenders", () => client.listRenders({ jobId: job.id }));
    await step("regenerateClip (clip00)", () =>
      client.regenerateClip({ jobId: job.id, clipId: "clip00", body: { note: "probe", device_family: "" } }),
    );
  }
  await step("listProjects (does it carry current_job_id?)", () => client.listProjects());
}

if (asJson) {
  console.log(JSON.stringify(log, null, 2));
} else {
  const failed = log.filter((l) => !l.ok);
  console.log(`\n${log.length - failed.length}/${log.length} operations returned 2xx`);
  for (const f of failed) console.log(`  HTTP ${f.status}  ${f.label}`);
}
