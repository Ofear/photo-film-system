/**
 * Serve the web app and forward its API calls to the **real** `src/pfs_api/`.
 *
 * Why a proxy instead of pointing the browser straight at uvicorn: `src/pfs_api/` installs no CORS
 * middleware, so a page on one origin calling it on another is refused by the browser before the
 * request is even sent. Same origin means there is no CORS question to answer, which is the same
 * trick `mock/server.js` uses by serving the app itself. The API is not modified to suit the
 * browser — see `docs/ccr/web-real-api-needs-cors-and-a-token.md` for what production needs.
 *
 *   .venv/bin/python web/dev/real_api.py --port 8099 --demo --subscribe --credits 2000
 *   node web/dev/serve.js --port 8788 --api http://127.0.0.1:8099
 *   # then open http://127.0.0.1:8788
 *
 * Every proxied request is logged with the status that came back, so what answered is never a
 * guess. It also refuses to start if something else already owns the port, and says so — the
 * mistake this project has already paid for once was reading a foreign server's replies as ours.
 *
 * Flags:
 *   --port      the port to serve the app on (default 8788)
 *   --api       the upstream API origin (default http://127.0.0.1:8099)
 *   --media     serve placeholder images for /dev-media/* (default on). Real thumbnails are
 *               signed URLs at `media_base_url`, a host that does not exist in dev; start the
 *               launcher with --media-base-url http://127.0.0.1:<port>/dev-media/v1 to see them.
 *   --quiet     do not log each request
 */

import http from "node:http";
import fs from "node:fs/promises";
import path from "node:path";
import { fileURLToPath } from "node:url";
import { BASE_URL } from "../src/api/generated/spec.js";

const WEB_ROOT = path.resolve(path.dirname(fileURLToPath(import.meta.url)), "..");

const argv = process.argv.slice(2);
const arg = (name, fallback) => {
  const i = argv.indexOf(`--${name}`);
  return i === -1 ? fallback : argv[i + 1];
};
const PORT = Number(arg("port", 8788));
const UPSTREAM = String(arg("api", "http://127.0.0.1:8099")).replace(/\/$/, "");
const QUIET = argv.includes("--quiet");

const MIME = {
  ".html": "text/html; charset=utf-8",
  ".js": "text/javascript; charset=utf-8",
  ".css": "text/css; charset=utf-8",
  ".svg": "image/svg+xml",
  ".json": "application/json; charset=utf-8",
  ".map": "application/json; charset=utf-8",
};

/** A labelled placeholder, generated rather than stored, standing in for an unreachable thumbnail. */
function placeholderSvg(label) {
  let h = 0;
  for (const ch of label) h = (h * 31 + ch.charCodeAt(0)) % 360;
  return `<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 320 180" width="320" height="180" role="img" aria-label="${label}">
  <rect width="320" height="180" fill="hsl(${h} 34% 32%)"/>
  <text x="160" y="96" text-anchor="middle" font-family="ui-monospace, monospace" font-size="13" fill="rgba(255,255,255,.9)">${label}</text>
  <text x="160" y="120" text-anchor="middle" font-family="ui-monospace, monospace" font-size="10" fill="rgba(255,255,255,.55)">dev placeholder</text>
</svg>`;
}

/** Read the whole body. The API's uploads are small and this keeps the proxy honest about size. */
async function readBody(req) {
  const chunks = [];
  for await (const c of req) chunks.push(c);
  return Buffer.concat(chunks);
}

/**
 * Forward one request upstream, unchanged apart from `host`. `authorization` and `content-type`
 * are passed through verbatim — the multipart boundary in particular must survive, because a
 * rewritten one turns a valid upload into a 422 that looks like an app bug.
 */
async function proxy(req, res, pathname, search) {
  const body = ["GET", "HEAD"].includes(req.method) ? undefined : await readBody(req);
  const headers = { ...req.headers };
  delete headers.host;
  delete headers.connection;
  delete headers["content-length"]; // fetch recomputes it from the buffer

  const target = `${UPSTREAM}${pathname}${search}`;
  let upstream;
  try {
    upstream = await fetch(target, { method: req.method, headers, body });
  } catch (err) {
    if (!QUIET) console.log(`  ${req.method} ${pathname} -> upstream unreachable: ${err.message}`);
    res.writeHead(502, { "content-type": "application/json" });
    return res.end(
      JSON.stringify({
        violations: [
          {
            rule_id: "upstream_unreachable",
            severity: "blocking",
            message: `${UPSTREAM} did not answer (${err.message}). Is web/dev/real_api.py running?`,
            overridden: false,
          },
        ],
      }),
    );
  }

  const buffer = Buffer.from(await upstream.arrayBuffer());
  const out = {};
  for (const [k, v] of upstream.headers) {
    if (!["content-encoding", "transfer-encoding", "connection", "content-length"].includes(k)) out[k] = v;
  }
  out["content-length"] = String(buffer.length);
  if (!QUIET) console.log(`  ${req.method} ${pathname}${search} -> ${upstream.status} (${buffer.length}B from ${UPSTREAM})`);
  res.writeHead(upstream.status, out);
  res.end(buffer);
}

const server = http.createServer(async (req, res) => {
  const url = new URL(req.url ?? "/", "http://localhost");
  const pathname = decodeURIComponent(url.pathname);

  if (pathname.startsWith(BASE_URL)) return proxy(req, res, pathname, url.search);

  if (pathname.startsWith("/dev-media/")) {
    const label = path.basename(pathname).replace(/\.(jpg|jpeg|png|svg|mp4)$/i, "");
    res.writeHead(200, { "content-type": "image/svg+xml", "cache-control": "no-store" });
    return res.end(placeholderSvg(label));
  }

  // Static app. Same files `mock/server.js` serves, from the same root.
  const rel = pathname === "/" ? "index.html" : pathname.replace(/^\/+/, "");
  const file = path.resolve(WEB_ROOT, rel);
  if (!file.startsWith(WEB_ROOT)) {
    res.writeHead(403).end("no");
    return;
  }
  try {
    const data = await fs.readFile(file);
    res.writeHead(200, {
      "content-type": MIME[path.extname(file)] ?? "application/octet-stream",
      "cache-control": "no-store",
    });
    res.end(data);
  } catch {
    res.writeHead(404, { "content-type": "text/plain" }).end(`no such file: ${rel}`);
  }
});

server.on("error", (err) => {
  if (err.code === "EADDRINUSE") {
    console.error(
      `port ${PORT} is already taken, and whatever is answering there is NOT this server — ` +
        `do not read its replies as ours. Try --port ${PORT + 1}.`,
    );
    process.exit(1);
  }
  throw err;
});

server.listen(PORT, "127.0.0.1", () => {
  console.log(`PFS web app (real API): http://127.0.0.1:${PORT}`);
  console.log(`  ${BASE_URL}/*  ->  ${UPSTREAM}${BASE_URL}/*   (same origin, so no CORS)`);
  console.log(`  /dev-media/*   ->  generated placeholders for unreachable signed media URLs`);
});
