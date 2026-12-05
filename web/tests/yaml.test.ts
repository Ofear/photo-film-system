/**
 * The YAML subset parser. It is the foundation of the generated client, so a bug
 * here becomes a wrong client rather than an error — which is why it is tested
 * against the real `openapi.yaml` and not only against toy input.
 */

import { test, describe } from "node:test";
import assert from "node:assert/strict";
import fs from "node:fs";
import path from "node:path";
import { parseYaml } from "../tools/yaml.js";

const SPEC_PATH = path.resolve(import.meta.dirname, "..", "..", "openapi.yaml");

describe("parseYaml — the subset openapi.yaml uses", () => {
  test("block mappings and nesting", () => {
    assert.deepEqual(parseYaml("a: 1\nb:\n  c: two\n  d: true\n"), { a: 1, b: { c: "two", d: true } });
  });

  test("block sequences, including maps opened on the dash line", () => {
    assert.deepEqual(parseYaml("items:\n  - name: a\n    in: path\n  - name: b\n"), {
      items: [{ name: "a", in: "path" }, { name: "b" }],
    });
  });

  test("flow mappings and sequences, nested", () => {
    assert.deepEqual(parseYaml('p: [{ $ref: "#/x" }, { a: { b: 2 } }]\n'), {
      p: [{ $ref: "#/x" }, { a: { b: 2 } }],
    });
  });

  test("a flow entry may omit its value — openapi.yaml relies on this by accident", () => {
    // `{ description: What to change, in the user's own words }` — the comma cuts
    // the plain scalar, leaving a keyless entry. pyyaml reads it the same way.
    assert.deepEqual(parseYaml("x: { description: What to change, in the user's own words }"), {
      x: { description: "What to change", "in the user's own words": null },
    });
  });

  test("literal block scalars keep their line breaks and are dedented", () => {
    const doc = parseYaml("d: |\n  line one\n  line two\nafter: 1\n");
    assert.equal(doc.d, "line one\nline two\n");
    assert.equal(doc.after, 1);
  });

  test("folded block scalars join lines with a space", () => {
    assert.equal(parseYaml("d: >\n  one\n  two\n").d, "one two\n");
  });

  test("chomping indicators", () => {
    assert.equal(parseYaml("d: |-\n  one\n").d, "one");
  });

  test("comments are stripped, but not inside quotes", () => {
    assert.deepEqual(parseYaml('# lead\na: 1 # trailing\nb: "has # inside"\n'), { a: 1, b: "has # inside" });
  });

  test("quoted scalars, escapes, and doubled single quotes", () => {
    assert.equal(parseYaml('a: "tab\\there"').a, "tab\there");
    assert.equal(parseYaml("a: 'it''s'").a, "it's");
  });

  test("scalar coercion follows the core schema", () => {
    const doc = parseYaml("i: 42\nf: 1.5\nt: true\nn: null\ntilde: ~\nver: 3.1.0\nneg: -7\n");
    assert.deepEqual(doc, { i: 42, f: 1.5, t: true, n: null, tilde: null, ver: "3.1.0", neg: -7 });
  });

  test("keys may be quoted, as HTTP status codes are", () => {
    assert.deepEqual(parseYaml('"200": { description: ok }\n"402": { x: 1 }'), {
      "200": { description: "ok" },
      "402": { x: 1 },
    });
  });

  test("a sequence at the key's own indentation is still that key's value", () => {
    assert.deepEqual(parseYaml("security:\n- bearerAuth: []\n"), { security: [{ bearerAuth: [] }] });
  });

  test("unsupported constructs fail loudly rather than parsing to something wrong", () => {
    assert.throws(() => parseYaml("a: &anchor 1\nb: *anchor\n"), /not supported/);
    assert.throws(() => parseYaml("a: { b: 1"), /flow mapping/);
    assert.throws(() => parseYaml('a: "unterminated'), /unterminated/);
  });
});

describe("parseYaml against the real contract", () => {
  const spec = parseYaml(fs.readFileSync(SPEC_PATH, "utf8"));

  test("the document's spine is intact", () => {
    assert.equal(spec.openapi, "3.1.0");
    assert.equal(spec.info.title, "PFS API");
    assert.deepEqual(spec.servers, [{ url: "/api/v1" }]);
    assert.deepEqual(spec.security, [{ bearerAuth: [] }]);
  });

  test("every path and operation is present", () => {
    assert.equal(Object.keys(spec.paths).length, 13);
    const ids = Object.values(spec.paths).flatMap((item: any) =>
      Object.entries(item)
        // `put` belongs here. It was absent until `editStoryboard` arrived, which
        // means a PUT operation was invisible to this test rather than merely
        // uncounted — the check would have passed with the whole operation missing.
        .filter(([m]) => ["get", "post", "put", "patch", "delete"].includes(m))
        .map(([, op]: [string, any]) => op.operationId),
    );
    assert.equal(ids.length, 18);
    assert.ok(ids.includes("getStoryboard"));
    assert.ok(ids.includes("approveStoryboard"));
    assert.ok(ids.includes("regenerateClip"));
    assert.ok(ids.includes("resolveEscalation"), "the free escalation resolution S1 added");
    assert.ok(ids.includes("editStoryboard"), "the storyboard editor's write-back S9 added");
  });

  test("every component schema survives with its enums", () => {
    // 13 since S9 added `DeviceOption` — the device library as the storyboard
    // editor needs to render it. Deliberately a count and not a name list: what it
    // guards is a schema silently disappearing, and it was called "the twelve
    // component schemas" until the thirteenth arrived, which is a trap for the next
    // reader rather than a test.
    assert.equal(Object.keys(spec.components.schemas).length, 13);
    assert.ok(spec.components.schemas.DeviceOption !== undefined);
    assert.deepEqual(spec.components.schemas.PolicyFlag.properties.severity.enum, [
      "blocking",
      "degrading",
      "cosmetic",
    ]);
    assert.equal(spec.components.schemas.ClipPlan.properties.duration_s.type, "integer");
  });

  test("the 402 body keeps all four fields the UI needs for a top-up", () => {
    const props = spec.components.responses.PaymentRequired.content["application/json"].schema.properties;
    assert.deepEqual(Object.keys(props), ["reason", "required_credits", "available_credits", "shortfall_credits"]);
    assert.deepEqual(props.reason.enum, ["no_subscription", "insufficient_credits"]);
  });

  test("a multi-line description block scalar comes through whole", () => {
    const desc = spec.paths["/projects/{projectId}/storyboard"].get.description;
    assert.match(desc, /highest-value screen/);
    assert.match(desc, /V10\/V11 are deliberately absent/);
    assert.ok(desc.includes("\n"), "should be a multi-line block scalar");
  });

  test("retry_budget_per_clip keeps its bounds — the UI enforces the same ones", () => {
    const body = spec.paths["/projects/{projectId}/storyboard"].post.requestBody.content["application/json"].schema;
    assert.equal(body.properties.retry_budget_per_clip.minimum, 1);
    assert.equal(body.properties.retry_budget_per_clip.maximum, 3);
    assert.equal(body.properties.retry_budget_per_clip.default, 2);
  });
});
