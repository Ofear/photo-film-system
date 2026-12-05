/**
 * The mock server. `node:http` only — npm is unusable here (see web/README.md).
 *
 * Routing comes from `src/api/generated/spec.js`, which is generated from
 * `openapi.yaml`. That is the point: the mock and the client read the *same*
 * generated operation table, so a path can never drift between them, and an
 * operation added to the contract shows up here as a 501 with its own name
 * rather than as a silent 404.
 *
 * It also serves the app itself, so `index.html` and the API share an origin and
 * there is no CORS story to invent.
 *
 * Run: node web/mock/server.js [--port 8787] [--scenario happy]
 */

import http from "node:http";
import fs from "node:fs/promises";
import path from "node:path";
import { fileURLToPath } from "node:url";
import { OPERATIONS, BASE_URL } from "../src/api/generated/spec.js";
import { MockWorld, SCENARIOS } from "./world.js";

const WEB_ROOT = path.resolve(path.dirname(fileURLToPath(import.meta.url)), "..");

/** Compile each operation's path template into a matcher, once. */
const ROUTES = OPERATIONS.map((op) => ({
  op,
  method: op.method,
  regex: new RegExp(`^${op.path.replace(/[.*+?^${}()|[\]\\]/g, "\\$&").replace(/\\\{(\w+)\\\}/g, "(?<$1>[^/]+)")}$`),
})).sort((a, b) => b.op.path.length - a.op.path.length);

const MIME = {
  ".html": "text/html; charset=utf-8",
  ".js": "text/javascript; charset=utf-8",
  ".css": "text/css; charset=utf-8",
  ".svg": "image/svg+xml",
  ".json": "application/json; charset=utf-8",
  ".map": "application/json; charset=utf-8",
};

/** @param {http.ServerResponse} res */
function sendJson(res, status, body) {
  const text = body === null || body === undefined ? "" : JSON.stringify(body);
  res.writeHead(status, {
    "content-type": "application/json; charset=utf-8",
    "content-length": Buffer.byteLength(text),
    "cache-control": "no-store",
  });
  res.end(text);
}

/** @param {http.IncomingMessage} req */
async function readBody(req) {
  const chunks = [];
  for await (const c of req) chunks.push(c);
  return Buffer.concat(chunks);
}

/**
 * Count the parts of a multipart upload without parsing it. The mock only needs
 * "how many files"; parsing multipart properly would be a package we do not have
 * and a fidelity we do not need.
 */
function countFileParts(buffer, contentType) {
  const m = /boundary=(?:"([^"]+)"|([^;]+))/i.exec(contentType ?? "");
  if (m === null) return 0;
  const boundary = (m[1] ?? m[2]).trim();
  return buffer.toString("latin1").split(`--${boundary}`).filter((p) => /content-disposition:\s*form-data/i.test(p)).length;
}

/**
 * A placeholder image, generated rather than stored, so the fixture set needs no
 * binary assets. The label is the asset or clip id, which makes the curation and
 * progress grids readable while still being obviously not a photograph.
 */
function placeholderSvg(label, tint) {
  return `<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 320 180" width="320" height="180" role="img" aria-label="${label}">
  <rect width="320" height="180" fill="${tint}"/>
  <g fill="none" stroke="rgba(255,255,255,.25)" stroke-width="1">
    <path d="M0 60h320M0 120h320M107 0v180M213 0v180"/>
  </g>
  <text x="160" y="96" text-anchor="middle" font-family="ui-monospace, monospace" font-size="16" fill="rgba(255,255,255,.9)">${label}</text>
</svg>`;
}

/** Deterministic tint per id, so a clip keeps the same colour between polls. */
function tintFor(id) {
  let h = 0;
  for (const ch of id) h = (h * 31 + ch.charCodeAt(0)) % 360;
  return `hsl(${h} 34% 32%)`;
}

/** @param {{scenario?: string}} [opts] */
export function createServer(opts = {}) {
  const world = new MockWorld({ scenario: opts.scenario ?? "happy" });

  const server = http.createServer(async (req, res) => {
    const url = new URL(req.url ?? "/", "http://localhost");
    const pathname = decodeURIComponent(url.pathname);

    try {
      // -- mock controls (deliberately outside the contract's namespace) ----
      if (pathname.startsWith("/__mock/")) return await handleControl(world, req, res, pathname, url);

      // -- generated placeholder media --------------------------------------
      if (pathname.startsWith("/mock-assets/")) {
        const label = path.basename(pathname).replace(/\.(jpg|png|svg|mp4|kdenlive)$/, "");
        const svg = placeholderSvg(label, tintFor(label));
        res.writeHead(200, { "content-type": "image/svg+xml", "cache-control": "no-store" });
        return res.end(svg);
      }

      // -- API ---------------------------------------------------------------
      if (pathname.startsWith(BASE_URL)) {
        const apiPath = pathname.slice(BASE_URL.length) || "/";
        const match = ROUTES.find((r) => r.method === req.method && r.regex.test(apiPath));
        if (match === undefined) {
          const pathExists = ROUTES.some((r) => r.regex.test(apiPath));
          return sendJson(res, pathExists ? 405 : 404, {
            violations: [
              {
                rule_id: pathExists ? "method_not_allowed" : "not_found",
                severity: "blocking",
                message: `${req.method} ${apiPath} is not in openapi.yaml`,
                overridden: false,
              },
            ],
          });
        }

        // Every path in the contract declares bearerAuth, so an unauthenticated
        // request is refused. 401 is undeclared in the document (noted in
        // docs/ccr/api-gate-reject-and-402.md §3 as an HTTP basic, not a defect).
        const auth = req.headers.authorization ?? "";
        if (!/^Bearer\s+\S+/i.test(auth)) {
          return sendJson(res, 401, {
            violations: [{ rule_id: "unauthorized", severity: "blocking", message: "a bearer token is required", overridden: false }],
          });
        }

        const raw = await readBody(req);
        const contentType = req.headers["content-type"] ?? "";
        let body;
        let fileCount = 0;
        if (raw.length > 0 && contentType.includes("multipart/form-data")) {
          fileCount = countFileParts(raw, contentType);
        } else if (raw.length > 0) {
          try {
            body = JSON.parse(raw.toString("utf8"));
          } catch {
            return sendJson(res, 400, {
              violations: [{ rule_id: "malformed_json", severity: "blocking", message: "request body is not valid JSON", overridden: false }],
            });
          }
        }

        const params = match.regex.exec(apiPath)?.groups ?? {};
        const query = Object.fromEntries([...url.searchParams.entries()].map(([k, v]) => [k, /^\d+$/.test(v) ? Number(v) : v]));

        // Polling the job is what advances the world, so the browser sees a film
        // progress without the tests depending on wall-clock time.
        if (match.op.operationId === "getJob") world.tick();

        const result = world.handle(match.op.operationId, { params, body, query, fileCount });
        return sendJson(res, result.status, result.body);
      }

      // -- static app --------------------------------------------------------
      return await serveStatic(res, pathname);
    } catch (err) {
      return sendJson(res, 500, {
        violations: [{ rule_id: "mock_error", severity: "blocking", message: String(err?.stack ?? err), overridden: false }],
      });
    }
  });

  return { server, world };
}

/** @param {MockWorld} world */
async function handleControl(world, req, res, pathname, url) {
  const action = pathname.slice("/__mock/".length);
  if (action === "state") {
    return sendJson(res, 200, {
      scenario: world.scenarioName,
      scenarios: Object.keys(SCENARIOS),
      credits: world.getCredits().body,
      projects: [...world.projects.values()].map((p) => ({ id: p.id, name: p.name, status: p.status, job_id: p.job_id ?? null })),
      ledger_rows: world.ledger.length,
    });
  }
  if (action === "tick") {
    const n = Number(url.searchParams.get("n") ?? 1);
    for (let i = 0; i < n; i++) world.tick();
    return sendJson(res, 200, { ticked: n });
  }
  if (action === "reset") {
    world.reset(url.searchParams.get("scenario") ?? "happy");
    return sendJson(res, 200, { scenario: world.scenarioName });
  }
  if (action === "top-up") {
    return sendJson(res, 200, world.topUp(Number(url.searchParams.get("credits") ?? 500)).body);
  }
  if (action === "subscribe") {
    return sendJson(res, 200, world.subscribe(url.searchParams.get("plan") ?? "studio").body);
  }
  return sendJson(res, 404, { error: `unknown mock control: ${action}` });
}

async function serveStatic(res, pathname) {
  const rel = pathname === "/" ? "index.html" : pathname.replace(/^\/+/, "");
  const target = path.resolve(WEB_ROOT, rel);
  // Never serve outside web/ — a path-traversal request gets a 403, not a file.
  if (!target.startsWith(WEB_ROOT + path.sep)) {
    res.writeHead(403, { "content-type": "text/plain" });
    return res.end("forbidden");
  }
  try {
    const data = await fs.readFile(target);
    res.writeHead(200, {
      "content-type": MIME[path.extname(target)] ?? "application/octet-stream",
      "cache-control": "no-store",
    });
    return res.end(data);
  } catch {
    res.writeHead(404, { "content-type": "text/plain; charset=utf-8" });
    return res.end(`not found: ${pathname}`);
  }
}

// Started directly (not imported by a test).
if (process.argv[1] === fileURLToPath(import.meta.url)) {
  const arg = (name, fallback) => {
    const i = process.argv.indexOf(`--${name}`);
    return i === -1 ? fallback : process.argv[i + 1];
  };
  const port = Number(arg("port", 8787));
  const scenario = arg("scenario", "happy");
  const { server } = createServer({ scenario });

  // An occupied port used to surface as an unhandled 'error' event and a stack
  // trace. Worse than ugly: something else answering on 8787 gets mistaken for
  // this mock, and its replies get read as ours. Say which port and move on.
  server.on("error", (err) => {
    if (err.code === "EADDRINUSE") {
      console.error(`port ${port} is already in use — try: node mock/server.js --port ${port + 1}`);
      console.error("  (if something is already answering there, it is NOT this mock — check before trusting its responses)");
      process.exit(1);
    }
    if (err.code === "EACCES") {
      console.error(`not allowed to bind port ${port} — try a port above 1024, e.g. --port 8787`);
      process.exit(1);
    }
    throw err;
  });

  server.listen(port, () => {
    console.log(`PFS mock + web app: http://localhost:${port}   (scenario: ${scenario})`);
    console.log(`  API      ${BASE_URL}  ·  ${OPERATIONS.length} operations from openapi.yaml`);
    console.log(`  controls /__mock/state · /__mock/tick?n=5 · /__mock/reset?scenario=${Object.keys(SCENARIOS).join("|")}`);
  });
}
