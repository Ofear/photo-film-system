/**
 * The runtime API target.
 *
 * The app has to be able to point at either server — the mock or the real `src/pfs_api/` — and the
 * default must stay the same-origin `/api/v1` the mock serves, because 309 tests and the whole
 * mock story depend on no configuration being needed. Both halves of that are asserted here.
 */

import { test, describe } from "node:test";
import assert from "node:assert/strict";
import {
  resolveApiConfig,
  persistApiConfig,
  describeApiTarget,
  clearStoredApiConfig,
  STORAGE_KEYS,
  DEFAULT_TOKEN,
} from "../src/api/config.js";
import { BASE_URL } from "../src/api/generated/spec.js";

/** A `localStorage` stand-in. `throws` models a browser with storage disabled. */
function fakeStorage(initial: Record<string, string> = {}, opts: { throws?: boolean } = {}) {
  const map = new Map(Object.entries(initial));
  return {
    map,
    getItem(key: string) {
      if (opts.throws) throw new Error("storage disabled");
      return map.has(key) ? map.get(key)! : null;
    },
    setItem(key: string, value: string) {
      if (opts.throws) throw new Error("storage disabled");
      map.set(key, value);
    },
    removeItem(key: string) {
      if (opts.throws) throw new Error("storage disabled");
      map.delete(key);
    },
  };
}

describe("resolveApiConfig", () => {
  test("with nothing set it is the contract's own prefix on this origin", () => {
    const config = resolveApiConfig();
    assert.equal(config.baseUrl, BASE_URL);
    assert.equal(config.baseUrl, "/api/v1");
    assert.equal(config.baseUrlSource, "default");
    assert.equal(config.token, DEFAULT_TOKEN);
  });

  test("?api= points the app at another server", () => {
    const config = resolveApiConfig({ search: "?api=http://127.0.0.1:8099/api/v1&token=dev-token" });
    assert.equal(config.baseUrl, "http://127.0.0.1:8099/api/v1");
    assert.equal(config.baseUrlSource, "query");
    assert.equal(config.token, "dev-token");
    assert.equal(config.tokenSource, "query");
  });

  test("the query wins over storage, and storage over an injected page config", () => {
    const storage = fakeStorage({ [STORAGE_KEYS.baseUrl]: "http://stored/api/v1" });
    const globals = { PFS_CONFIG: { apiBaseUrl: "http://injected/api/v1" } };

    assert.equal(
      resolveApiConfig({ search: "?api=http://query/api/v1", storage, globals }).baseUrl,
      "http://query/api/v1",
    );
    assert.equal(resolveApiConfig({ storage, globals }).baseUrl, "http://stored/api/v1");
    assert.equal(resolveApiConfig({ globals }).baseUrl, "http://injected/api/v1");
    assert.equal(resolveApiConfig({}).baseUrl, BASE_URL);
  });

  test("a trailing slash cannot become a double slash in a request path", () => {
    const config = resolveApiConfig({ search: "?api=http://127.0.0.1:8099/api/v1/" });
    assert.equal(config.baseUrl, "http://127.0.0.1:8099/api/v1");
  });

  test("an empty value is not a value — it falls through instead of blanking the base URL", () => {
    const storage = fakeStorage({ [STORAGE_KEYS.baseUrl]: "http://stored/api/v1" });
    const config = resolveApiConfig({ search: "?api=&token=", storage });
    assert.equal(config.baseUrl, "http://stored/api/v1");
    assert.equal(config.token, DEFAULT_TOKEN);
  });

  test("storage being disabled does not stop the app booting", () => {
    const config = resolveApiConfig({ storage: fakeStorage({}, { throws: true }) });
    assert.equal(config.baseUrl, BASE_URL);
    assert.equal(config.token, DEFAULT_TOKEN);
  });
});

describe("persistApiConfig", () => {
  test("a target from the URL survives a reload", () => {
    const storage = fakeStorage();
    persistApiConfig(
      resolveApiConfig({ search: "?api=http://127.0.0.1:8099/api/v1&token=t", storage }),
      storage,
    );
    assert.equal(storage.map.get(STORAGE_KEYS.baseUrl), "http://127.0.0.1:8099/api/v1");
    assert.equal(storage.map.get(STORAGE_KEYS.token), "t");
    // The reload: no query string, and the same target comes back.
    assert.equal(resolveApiConfig({ storage }).baseUrl, "http://127.0.0.1:8099/api/v1");
  });

  test("the default is never written, so a page served by the mock stays unconfigured", () => {
    const storage = fakeStorage();
    persistApiConfig(resolveApiConfig({ storage }), storage);
    assert.equal(storage.map.size, 0);
  });

  test("clearing it goes back to whatever serves the page", () => {
    const storage = fakeStorage({ [STORAGE_KEYS.baseUrl]: "http://elsewhere/api/v1" });
    clearStoredApiConfig(storage);
    assert.equal(resolveApiConfig({ storage }).baseUrl, BASE_URL);
  });
});

describe("describeApiTarget", () => {
  test("names the origin when there is one, because a wrong target looks like a working one", () => {
    const line = describeApiTarget(resolveApiConfig({ search: "?api=http://127.0.0.1:8099/api/v1" }));
    assert.match(line, /127\.0\.0\.1:8099/);
    assert.match(line, /set by query/);
  });

  test("says which origin it means when the path is relative", () => {
    assert.match(describeApiTarget(resolveApiConfig()), /\/api\/v1 \(this origin\)/);
  });
});
