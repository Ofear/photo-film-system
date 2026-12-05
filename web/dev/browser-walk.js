/**
 * Click the app through a real browser against whichever server it is pointed at, and print the
 * sentences a user would actually read at each step.
 *
 * `probe.js` proves the HTTP conversation with the generated client. This proves the *app* —
 * buttons, screens, the resume path — over the same real HTTP, in Chrome, with no test shim in the
 * way. It exists because the app had never once run against `src/pfs_api/`, and a page that boots
 * is not the same as a page that can complete a gate.
 *
 *   node web/dev/browser-walk.js --url http://127.0.0.1:8789
 *   node web/dev/browser-walk.js --url http://127.0.0.1:8788     # the mock, same walk
 *   node web/dev/browser-walk.js --url http://127.0.0.1:8789 --keep    # leave Chrome running
 *
 * Zero dependencies, like everything else here: Chrome is driven over the DevTools Protocol using
 * Node 22's built-in `WebSocket` and `fetch`. Nothing is installed and nothing is bundled.
 */

import { spawn } from "node:child_process";
import fs from "node:fs/promises";
import os from "node:os";
import path from "node:path";

const argv = process.argv.slice(2);
const arg = (name, fallback) => {
  const i = argv.indexOf(`--${name}`);
  return i === -1 ? fallback : argv[i + 1];
};
const APP_URL = String(arg("url", "http://127.0.0.1:8789"));
const KEEP = argv.includes("--keep");
const CHROME = String(arg("chrome", "google-chrome"));
const DEBUG_PORT = Number(arg("debug-port", 9222));

const profile = await fs.mkdtemp(path.join(os.tmpdir(), "pfs-walk-"));
const chrome = spawn(
  CHROME,
  [
    "--headless=new",
    "--disable-gpu",
    "--no-first-run",
    "--no-default-browser-check",
    `--user-data-dir=${profile}`,
    `--remote-debugging-port=${DEBUG_PORT}`,
    "about:blank",
  ],
  { stdio: "ignore" },
);

/** Wait for a condition, polling. No wall-clock sleeps longer than needed. */
async function until(what, fn, { tries = 100, every = 100 } = {}) {
  for (let i = 0; i < tries; i++) {
    try {
      const value = await fn();
      if (value) return value;
    } catch {
      /* not ready */
    }
    await new Promise((r) => setTimeout(r, every));
  }
  throw new Error(`timed out waiting for ${what}`);
}

const version = await until("Chrome's debugging port", async () => {
  const res = await fetch(`http://127.0.0.1:${DEBUG_PORT}/json/version`);
  return res.ok ? res.json() : null;
});
console.log(`browser: ${version["Browser"]}`);

const target = await (await fetch(`http://127.0.0.1:${DEBUG_PORT}/json/new?${encodeURIComponent(APP_URL)}`, { method: "PUT" })).json();
const ws = new WebSocket(target.webSocketDebuggerUrl);
await new Promise((resolve, reject) => {
  ws.addEventListener("open", resolve, { once: true });
  ws.addEventListener("error", reject, { once: true });
});

let nextId = 0;
const pending = new Map();
ws.addEventListener("message", (event) => {
  const msg = JSON.parse(event.data);
  const entry = pending.get(msg.id);
  if (entry === undefined) return;
  pending.delete(msg.id);
  if (msg.error) entry.reject(new Error(JSON.stringify(msg.error)));
  else entry.resolve(msg.result);
});

function send(method, params = {}) {
  const id = ++nextId;
  ws.send(JSON.stringify({ id, method, params }));
  return new Promise((resolve, reject) => pending.set(id, { resolve, reject }));
}

/** Evaluate an expression in the page and return its value. */
async function evaluate(expression) {
  const { result, exceptionDetails } = await send("Runtime.evaluate", {
    expression,
    awaitPromise: true,
    returnByValue: true,
  });
  if (exceptionDetails !== undefined) throw new Error(exceptionDetails.text ?? JSON.stringify(exceptionDetails));
  return result.value;
}

/** The page's visible text, collapsed — what a person reads. */
const TEXT = `document.getElementById("app")?.innerText.replace(/\\n{2,}/g, "\\n").trim() ?? "(no #app)"`;

/** Click the first element whose text matches, and say whether it was found. */
async function click(pattern) {
  const found = await evaluate(`(() => {
    const re = new RegExp(${JSON.stringify(pattern)}, "i");
    const nodes = [...document.querySelectorAll("button, a, summary, [role=button]")];
    const hit = nodes.find((n) => re.test(n.textContent ?? ""));
    if (hit === undefined) return null;
    hit.scrollIntoView();
    hit.click();
    return (hit.textContent ?? "").trim().slice(0, 80);
  })()`);
  console.log(found === null ? `  (no button matching /${pattern}/)` : `  clicked: "${found}"`);
  return found;
}

/** Set an input's value the way a user typing does, so the app's oninput fires. */
async function type(selector, value) {
  return evaluate(`(() => {
    const el = document.querySelector(${JSON.stringify(selector)});
    if (el === null) return null;
    if (el.type === "checkbox") { el.checked = ${JSON.stringify(Boolean(value))}; }
    else { el.value = ${JSON.stringify(String(value))}; }
    el.dispatchEvent(new Event("input", { bubbles: true }));
    el.dispatchEvent(new Event("change", { bubbles: true }));
    return el.tagName + (el.type ? ":" + el.type : "");
  })()`);
}

/**
 * Put a real file into a real `<input type=file>` over the DevTools Protocol. This is the only
 * way to exercise the multipart branch the way a user does — `FormData` from a script proves the
 * client, not the screen.
 */
async function setFiles(selector, files) {
  const { root } = await send("DOM.getDocument", { depth: -1 });
  const { nodeId } = await send("DOM.querySelector", { nodeId: root.nodeId, selector });
  if (nodeId === 0) return false;
  await send("DOM.setFileInputFiles", { nodeId, files });
  return true;
}

function heading(text) {
  console.log(`\n=== ${text} ===`);
}

async function show(label) {
  const text = await evaluate(TEXT);
  const lines = String(text).split("\n").filter((l) => l.trim() !== "");
  console.log(`  --- ${label}: ${lines.length} lines on screen ---`);
  for (const line of lines.slice(0, 14)) console.log(`   | ${line}`);
  if (lines.length > 14) console.log(`   | ... ${lines.length - 14} more`);
  return String(text);
}

/** Requests the page actually made, with the status each one returned. */
const requests = [];
const methods = new Map();
await send("DOM.enable");
await send("Network.enable");
await send("Runtime.enable");
send("Log.enable").catch(() => {});
ws.addEventListener("message", (event) => {
  const msg = JSON.parse(event.data);
  if (msg.method === "Network.requestWillBeSent") {
    methods.set(msg.params.requestId, msg.params.request.method);
  }
  if (msg.method === "Network.responseReceived" && msg.params.response.url.includes("/api/v1")) {
    // The method matters: GET and POST /projects/{id}/storyboard are read and approval, and a
    // log that cannot tell them apart cannot show that the paywall was crossed.
    const verb = methods.get(msg.params.requestId) ?? "?";
    requests.push(`${msg.params.response.status} ${verb.padEnd(4)} ${msg.params.response.url.replace(/^https?:\/\/[^/]+/, "")}`);
  }
  if (msg.method === "Runtime.exceptionThrown") {
    console.log(`  PAGE ERROR: ${msg.params.exceptionDetails.text} ${msg.params.exceptionDetails.exception?.description ?? ""}`);
  }
});

heading(`load ${APP_URL}`);
await send("Page.enable");
await send("Page.navigate", { url: APP_URL });
await until("the app to render", async () => (await evaluate(TEXT)).length > 40);
// The first paint can be a "waiting" placeholder while the resume path is still fetching. Wait
// for the screen to settle rather than snapshotting a spinner and calling it the app's state.
// The first paint is often a "waiting" placeholder — every gate screen has one, because a gate
// can sit for days. Wait for something actionable rather than snapshotting a spinner and calling
// it the app's state.
await until(
  "a screen with something to do on it",
  async () => /Approve this set|Approve and spend|Create the project|beat table|Choose photos|Attach|Cancel this job/i.test(await evaluate(TEXT)),
  { tries: 60, every: 250 },
).catch(() => console.log("  (no actionable screen after 15s — the app is still waiting on the server)"));
const first = await show("on load");
console.log(`  header says: ${/API .*/.exec(first)?.[0] ?? "(no API target line)"}`);

// The app resumes the newest project, so which screen we land on depends on server state. A
// fresh server starts at "Start a film"; a seeded one is already at a gate.
if (/Create project/i.test(first)) {
  heading("start a film: name it and attest");
  await type('input[placeholder="Rosh Hashana 2026"]', "browser walk");
  await type("input[type=checkbox]", true);
  await click("^Create project$");
  await until("the add-photos screen", async () => /Add photos/i.test(await evaluate(TEXT)));
  await show("after creating the project");
}

if (/Add photos/i.test(await evaluate(TEXT))) {
  heading("upload photos through a real file input");
  const png = path.join(profile, "walk-photo.png");
  await fs.writeFile(
    png,
    Buffer.from(
      "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8z8DwHwAFAAH/q842iQAAAABJRU5ErkJggg==",
      "base64",
    ),
  );
  const attached = await setFiles('input[type="file"]', [png]);
  console.log(attached ? `  attached ${png} to the file input` : "  (no file input on this screen)");
  await new Promise((r) => setTimeout(r, 300));
  if ((await click("^Upload")) === null) {
    // No file input on this build, or the browser refused the file: the Drive folder is the
    // other half of the same operation and exercises the JSON branch instead.
    await type('input[placeholder="1AbC…"]', "drive_folder_walk");
    await click("Attach folder");
  }
  await new Promise((r) => setTimeout(r, 800));
  await show("after the upload");
  await click("Review the curated set");
  await until("Gate A", async () => /Approve this set|left out/i.test(await evaluate(TEXT)), { tries: 40, every: 250 }).catch(
    () => console.log("  (curation never arrived — see the request log below)"),
  );
  await show("Gate A");
}

if (/Approve this set/i.test(await evaluate(TEXT))) {
  heading("Gate A: approve the curated set");
  await click("Approve this set");
  await until("Gate B", async () => /beat table|What this will cost/i.test(await evaluate(TEXT)));
  await show("Gate B");
}

const atGateB = await evaluate(TEXT);
if (/Arrange the order and transitions/i.test(atGateB)) {
  heading("the storyboard editor: reorder and pick a transition");
  await click("Arrange the order and transitions");
  await new Promise((r) => setTimeout(r, 500));
  await show("editor");
  // Move the first photo down, then save — the two edits the screen exists for.
  await click("Move down|Later|▼");
  await new Promise((r) => setTimeout(r, 300));
  await click("Save|Apply|Re-?plan");
  await new Promise((r) => setTimeout(r, 800));
  await show("after saving the edit");
  await click("Back|Gate B|Done|Continue");
  await new Promise((r) => setTimeout(r, 500));
}

if (/Approve and spend/i.test(await evaluate(TEXT))) {
  heading("Gate B: approve, which is where money starts");
  await click("Approve and spend");
  await new Promise((r) => setTimeout(r, 1200));
  await show("after approval");
}

heading("what the page asked the server");
for (const line of requests) console.log(`  ${line}`);

if (!KEEP) {
  ws.close();
  chrome.kill();
  // Chrome writes to its profile as it exits, so a single rm can race it.
  await fs.rm(profile, { recursive: true, force: true, maxRetries: 5, retryDelay: 200 }).catch(() => {});
} else {
  console.log(`\nChrome left running on port ${DEBUG_PORT} (profile ${profile})`);
}
