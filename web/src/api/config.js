/**
 * Which server the app talks to, decided at runtime.
 *
 * There are two servers that answer this contract: `web/mock/server.js` and the real
 * `src/pfs_api/` behind uvicorn (`web/dev/real_api.py`). The app used to be able to reach only
 * whichever one served the page, because the generated client's `BASE_URL` is the spec's
 * `/api/v1` — a same-origin path with no way to point it elsewhere without editing source.
 *
 * Resolution order, highest first. Each level exists for a different job:
 *
 * 1. **`?api=` / `?token=` in the URL** — the switch a person uses. Copy-pasteable, and it
 *    survives a reload because it is written through to storage.
 * 2. **`localStorage`** (`pfs.apiBaseUrl`, `pfs.token`) — what (1) wrote, or what a dev set by
 *    hand in the console.
 * 3. **`window.PFS_CONFIG`** — what a server injects into the page it serves, so a dev server can
 *    declare its own upstream without the URL carrying it.
 * 4. **The contract's own `/api/v1`**, same origin. Unchanged default, which is why the mock keeps
 *    working with no configuration at all.
 *
 * `?api=` is not a security boundary and is not treated as one: this is a browser app whose token
 * lives in `localStorage`, so anyone who can set the query string can already read the token from
 * the console. What it does need to avoid is *silently* sending credentials somewhere unexpected,
 * so the resolved target is returned with its source and the app prints it on screen. The trap it
 * exists for is real and already cost this project time: a foreign server answering on a port we
 * assumed was ours, and its replies being read as the mock's.
 */

import { BASE_URL } from "./generated/spec.js";

/** The keys this module reads and writes. Named here so nothing string-literals them twice. */
export const STORAGE_KEYS = { baseUrl: "pfs.apiBaseUrl", token: "pfs.token" };

/** The default bearer token. Both dev servers accept it; neither is a production auth story. */
export const DEFAULT_TOKEN = "dev-token";

/** Trailing slashes are stripped so `/api/v1/` and `/api/v1` cannot produce `//projects`. */
function clean(value) {
  const text = String(value ?? "").trim();
  return text === "" ? "" : text.replace(/\/+$/, "");
}

/**
 * Resolve the API target from the ambient environment.
 *
 * Every input is a parameter so this is testable without a browser: `search` is a query string,
 * `storage` anything with `getItem`/`setItem`, `globals` a stand-in for `window`.
 *
 * @returns {{baseUrl: string, token: string, baseUrlSource: string, tokenSource: string}}
 */
export function resolveApiConfig({ search = "", storage = null, globals = {} } = {}) {
  const params = new URLSearchParams(search.startsWith("?") ? search.slice(1) : search);
  const injected = globals.PFS_CONFIG ?? {};
  const read = (key) => {
    try {
      return storage === null ? null : storage.getItem(key);
    } catch {
      return null; // a browser with storage disabled must still boot
    }
  };

  const candidates = (queryName, storageKey, injectedName) => [
    [clean(params.get(queryName)), "query"],
    [clean(read(storageKey)), "storage"],
    [clean(injected[injectedName]), "injected"],
  ];

  const [baseUrl, baseUrlSource] = candidates("api", STORAGE_KEYS.baseUrl, "apiBaseUrl").find(
    ([value]) => value !== "",
  ) ?? [BASE_URL, "default"];
  const [token, tokenSource] = candidates("token", STORAGE_KEYS.token, "token").find(
    ([value]) => value !== "",
  ) ?? [DEFAULT_TOKEN, "default"];

  return { baseUrl, baseUrlSource, token, tokenSource };
}

/**
 * Persist whatever came from the URL, so a reload — and every later navigation — keeps the same
 * target. Values from storage or the page are already durable and are not rewritten.
 */
export function persistApiConfig(config, storage) {
  if (storage === null || storage === undefined) return config;
  try {
    if (config.baseUrlSource === "query") storage.setItem(STORAGE_KEYS.baseUrl, config.baseUrl);
    if (config.tokenSource === "query") storage.setItem(STORAGE_KEYS.token, config.token);
  } catch {
    /* storage disabled: the query string still applies to this page load */
  }
  return config;
}

/**
 * One line a person can read to answer "which server am I looking at". Shown in the app shell
 * rather than logged, because the failure it guards against looks exactly like success.
 */
export function describeApiTarget(config) {
  const where = config.baseUrl.startsWith("http")
    ? config.baseUrl
    : `${config.baseUrl} (this origin)`;
  const how = config.baseUrlSource === "default" ? "default" : `set by ${config.baseUrlSource}`;
  return `API ${where} — ${how}`;
}

/** Forget a hand-picked target and fall back to whatever serves the page. */
export function clearStoredApiConfig(storage) {
  if (storage === null || storage === undefined) return;
  try {
    storage.removeItem(STORAGE_KEYS.baseUrl);
    storage.removeItem(STORAGE_KEYS.token);
  } catch {
    /* nothing to clear */
  }
}
