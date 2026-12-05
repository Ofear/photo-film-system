/**
 * What the error banner shows for each error shape the two servers actually send.
 *
 * The contract types every error body as `violations`, and the mock only ever sends that shape.
 * The real `src/pfs_api/` sends it for everything it raises itself — but 401, 404 and a body
 * pydantic rejects arrive as FastAPI's `{"detail": ...}`. Measured, not assumed: the bodies below
 * are copied from responses recorded by `web/dev/probe.js` against both servers.
 */

import { test, describe } from "node:test";
import assert from "node:assert/strict";
import { errorBanner } from "../src/ui/components.js";
import { installFakeDom } from "./fake-dom.js";
import { ApiError } from "../src/api/generated/client.js";

installFakeDom();

/** The `<pre>` text the banner renders — the sentence the user gets. */
function bannerText(err: unknown) {
  const node = errorBanner(err) as any;
  const pre = node.children.find((c: any) => c.tagName === "PRE");
  assert.ok(pre !== undefined, "the banner should render a <pre> with the server's words");
  return pre.textContent;
}

describe("the banner shows what the server said", () => {
  test("the contract's own shape: rule_id and message", () => {
    const err = new ApiError(
      422,
      { violations: [{ rule_id: "gate_a.not_approved", severity: "blocking", message: "Gate A is mandatory: no film ships unattended" }] },
      "createJob",
    );
    (err as any).violations = (err as any).body.violations;
    assert.equal(bannerText(err), "gate_a.not_approved: Gate A is mandatory: no film ships unattended");
  });

  test("a real 401 — FastAPI's string detail, not the contract's shape", () => {
    // Recorded: GET /api/v1/projects with no Authorization header, uvicorn + src/pfs_api.
    const err = new ApiError(401, { detail: "missing bearer token" }, "listProjects");
    assert.equal(bannerText(err), "missing bearer token");
  });

  test("a real 404 says which thing was missing", () => {
    const err = new ApiError(404, { detail: "storyboard 'prj_000002' not found" }, "getStoryboard");
    assert.equal(bannerText(err), "storyboard 'prj_000002' not found");
  });

  test("a pydantic 422 names the field, one line each", () => {
    // Recorded when a client sends a field the contract does not have.
    const err = new ApiError(
      422,
      {
        detail: [
          { type: "list_type", loc: ["body", "overrides"], msg: "Input should be a valid list", input: {} },
          { type: "extra_forbidden", loc: ["body", "approved"], msg: "Extra inputs are not permitted", input: true },
        ],
      },
      "approveCuration",
    );
    assert.equal(
      bannerText(err),
      "body.overrides: Input should be a valid list\nbody.approved: Extra inputs are not permitted",
    );
  });

  test("with no recognised body it still says something true", () => {
    assert.match(bannerText(new ApiError(503, null, "getCredits")), /getCredits failed: HTTP 503/);
    assert.equal(bannerText(new ApiError(500, "upstream exploded", "getCredits")), "upstream exploded");
  });
});
