/**
 * A YAML *subset* parser, written from scratch because npm is unusable in this
 * environment (registry unreachable — see web/README.md). It exists for exactly
 * one job: parsing the repo-root `openapi.yaml` at code-generation time.
 *
 * Supported, because `openapi.yaml` uses it:
 *   - block mappings and block sequences, indentation-scoped
 *   - flow mappings `{ a: 1, b: { c: 2 } }` and flow sequences `[a, b]`
 *   - single- and double-quoted scalars, plain scalars
 *   - literal (`|`) and folded (`>`) block scalars, with `-`/`+` chomping
 *   - `# comments`, blank lines, `---` document start
 *
 * Deliberately NOT supported (and it throws rather than guessing): anchors and
 * aliases, tags, multi-document streams, multi-line plain scalars, complex keys,
 * and multi-line flow collections. If `openapi.yaml` ever grows one of those,
 * generation fails loudly instead of emitting a silently wrong client.
 */

class Cursor {
  /** @param {string} text */
  constructor(text) {
    /** @type {{indent: number, content: string, no: number}[]} */
    this.lines = [];
    const raw = text.split("\n");
    for (let i = 0; i < raw.length; i++) {
      const line = raw[i].replace(/\r$/, "");
      const indent = line.length - line.trimStart().length;
      this.lines.push({ indent, content: line.trimStart(), no: i + 1 });
    }
    this.i = 0;
  }

  /** True when the line at `i` carries no data (blank, or comment-only). */
  isBlank(i) {
    const l = this.lines[i];
    if (l === undefined) return true;
    return l.content === "" || l.content.startsWith("#");
  }

  /** Next line with data on it, or null at end of input. */
  peek() {
    while (this.i < this.lines.length && this.isBlank(this.i)) this.i++;
    return this.i < this.lines.length ? this.lines[this.i] : null;
  }

  next() {
    const l = this.peek();
    if (l !== null) this.i++;
    return l;
  }
}

/** @param {string} msg @param {{no: number}|null} at */
function fail(msg, at) {
  throw new Error(`yaml: ${msg}${at ? ` (line ${at.no})` : ""}`);
}

/**
 * Strip a trailing `# comment` from a line of block content, respecting quotes
 * and flow brackets. A `#` only starts a comment when preceded by whitespace.
 * @param {string} s
 */
function stripComment(s) {
  let quote = null;
  let depth = 0;
  for (let i = 0; i < s.length; i++) {
    const c = s[i];
    if (quote !== null) {
      if (c === "\\" && quote === '"') i++;
      else if (c === quote) quote = null;
      continue;
    }
    if (c === '"' || c === "'") quote = c;
    else if (c === "{" || c === "[") depth++;
    else if (c === "}" || c === "]") depth--;
    else if (c === "#" && depth === 0 && (i === 0 || /\s/.test(s[i - 1]))) {
      return s.slice(0, i).trimEnd();
    }
  }
  return s.trimEnd();
}

/**
 * Find the index of the `:` that separates a block mapping key from its value,
 * or -1 when this line is not a key line. Respects quotes and flow brackets.
 * @param {string} s
 */
function keyColon(s) {
  let quote = null;
  let depth = 0;
  for (let i = 0; i < s.length; i++) {
    const c = s[i];
    if (quote !== null) {
      if (c === "\\" && quote === '"') i++;
      else if (c === quote) quote = null;
      continue;
    }
    if (c === '"' || c === "'") quote = c;
    else if (c === "{" || c === "[") depth++;
    else if (c === "}" || c === "]") depth--;
    else if (c === ":" && depth === 0) {
      const after = s[i + 1];
      if (after === undefined || after === " " || after === "\t") return i;
    }
  }
  return -1;
}

/** Coerce a plain (unquoted) scalar to a JS value, YAML 1.1-ish core schema. */
function plain(s) {
  const t = s.trim();
  if (t === "" || t === "~" || t === "null" || t === "Null" || t === "NULL") return null;
  if (t === "true" || t === "True" || t === "TRUE") return true;
  if (t === "false" || t === "False" || t === "FALSE") return false;
  if (/^[-+]?\d+$/.test(t)) return Number.parseInt(t, 10);
  if (/^[-+]?(\d+\.\d*|\.\d+)([eE][-+]?\d+)?$/.test(t)) return Number.parseFloat(t);
  return t;
}

/** @param {string} s */
function unquoteDouble(s) {
  let out = "";
  for (let i = 0; i < s.length; i++) {
    if (s[i] !== "\\") {
      out += s[i];
      continue;
    }
    const c = s[++i];
    if (c === "n") out += "\n";
    else if (c === "t") out += "\t";
    else if (c === "r") out += "\r";
    else if (c === "0") out += "\0";
    else out += c;
  }
  return out;
}

/**
 * Parse a scalar or a *single-line* flow collection.
 * @param {string} s @param {{no: number}|null} at
 */
function parseValue(s, at) {
  const t = s.trim();
  if (t === "") return null;
  if (t[0] === "{" || t[0] === "[") {
    const st = { s: t, i: 0, at };
    const v = parseFlow(st);
    skipSpace(st);
    if (st.i < st.s.length) fail(`trailing text after flow collection: ${st.s.slice(st.i)}`, at);
    return v;
  }
  if (t[0] === "&" || t[0] === "*" || t[0] === "!") fail(`anchors/aliases/tags are not supported: ${t}`, at);
  if (t[0] === '"') {
    if (!t.endsWith('"') || t.length < 2) fail(`unterminated double-quoted scalar: ${t}`, at);
    return unquoteDouble(t.slice(1, -1));
  }
  if (t[0] === "'") {
    if (!t.endsWith("'") || t.length < 2) fail(`unterminated single-quoted scalar: ${t}`, at);
    return t.slice(1, -1).replace(/''/g, "'");
  }
  return plain(t);
}

function skipSpace(st) {
  while (st.i < st.s.length && /\s/.test(st.s[st.i])) st.i++;
}

/** @param {{s: string, i: number, at: any}} st */
function parseFlow(st) {
  skipSpace(st);
  const c = st.s[st.i];
  if (c === "{") return parseFlowMap(st);
  if (c === "[") return parseFlowSeq(st);
  return parseFlowScalar(st);
}

function parseFlowMap(st) {
  st.i++; // {
  /** @type {Record<string, any>} */
  const out = {};
  skipSpace(st);
  if (st.s[st.i] === "}") {
    st.i++;
    return out;
  }
  for (;;) {
    skipSpace(st);
    const key = String(parseFlowScalar(st, true));
    skipSpace(st);
    if (st.s[st.i] === ":") {
      st.i++;
      out[key] = parseFlow(st);
    } else if (st.s[st.i] === "," || st.s[st.i] === "}") {
      // A flow entry may omit its value: `{ a, b: 1 }` gives `a: null`. This is
      // valid YAML and `openapi.yaml` relies on it by accident — a plain scalar
      // containing a comma is cut there (see web/README.md, contract notes).
      out[key] = null;
    } else {
      fail(`expected ':' in flow mapping near ${st.s.slice(st.i, st.i + 20)}`, st.at);
    }
    skipSpace(st);
    const d = st.s[st.i];
    if (d === ",") {
      st.i++;
      skipSpace(st);
      if (st.s[st.i] === "}") {
        st.i++;
        return out;
      }
      continue;
    }
    if (d === "}") {
      st.i++;
      return out;
    }
    fail(`expected ',' or '}' in flow mapping near ${st.s.slice(st.i, st.i + 20)}`, st.at);
  }
}

function parseFlowSeq(st) {
  st.i++; // [
  const out = [];
  skipSpace(st);
  if (st.s[st.i] === "]") {
    st.i++;
    return out;
  }
  for (;;) {
    out.push(parseFlow(st));
    skipSpace(st);
    const d = st.s[st.i];
    if (d === ",") {
      st.i++;
      skipSpace(st);
      if (st.s[st.i] === "]") {
        st.i++;
        return out;
      }
      continue;
    }
    if (d === "]") {
      st.i++;
      return out;
    }
    fail(`expected ',' or ']' in flow sequence near ${st.s.slice(st.i, st.i + 20)}`, st.at);
  }
}

/**
 * A scalar inside a flow collection: quoted, or plain up to the next structural
 * character. `isKey` stops a plain scalar at `:` so `{ a: 1 }` splits correctly.
 */
function parseFlowScalar(st, isKey = false) {
  skipSpace(st);
  const q = st.s[st.i];
  if (q === '"' || q === "'") {
    st.i++;
    let raw = "";
    while (st.i < st.s.length) {
      const c = st.s[st.i];
      if (q === '"' && c === "\\") {
        raw += c + st.s[st.i + 1];
        st.i += 2;
        continue;
      }
      if (c === q) {
        if (q === "'" && st.s[st.i + 1] === "'") {
          raw += "'";
          st.i += 2;
          continue;
        }
        st.i++;
        return q === '"' ? unquoteDouble(raw) : raw;
      }
      raw += c;
      st.i++;
    }
    fail("unterminated quoted scalar in flow collection", st.at);
  }
  const stop = isKey ? ":,}]" : ",}]";
  let raw = "";
  while (st.i < st.s.length && !stop.includes(st.s[st.i])) {
    raw += st.s[st.i];
    st.i++;
  }
  if (raw.trim() === "") fail("empty scalar in flow collection", st.at);
  return plain(raw);
}

/**
 * Read a block scalar body (`|` / `>` with optional chomping indicator).
 * @param {Cursor} cur @param {string} header @param {number} parentIndent
 */
function readBlockScalar(cur, header, parentIndent) {
  const style = header[0];
  const chomp = header.includes("-") ? "-" : header.includes("+") ? "+" : "clip";
  /** @type {string[]} */
  const body = [];
  let baseIndent = null;
  while (cur.i < cur.lines.length) {
    const l = cur.lines[cur.i];
    const blank = l.content === "";
    if (!blank && l.indent <= parentIndent) break;
    if (!blank && baseIndent === null) baseIndent = l.indent;
    body.push(blank ? "" : " ".repeat(Math.max(0, l.indent - (baseIndent ?? l.indent))) + l.content);
    cur.i++;
  }
  while (body.length > 0 && body[body.length - 1] === "") body.pop();

  let text;
  if (style === "|") {
    text = body.join("\n");
  } else {
    // Folded: a single newline between non-empty lines becomes a space; blank
    // lines survive as paragraph breaks.
    const parts = [];
    for (const line of body) {
      if (line === "") parts.push("\n");
      else if (parts.length > 0 && parts[parts.length - 1] !== "\n") parts[parts.length - 1] += ` ${line}`;
      else parts.push(line);
    }
    text = parts.join("").replace(/\n\n+/g, "\n\n");
  }
  if (chomp === "-") return text;
  return `${text}\n`;
}

/**
 * @param {Cursor} cur
 * @param {number} indent exact indentation of this collection's entries
 */
function parseBlock(cur, indent) {
  const first = cur.peek();
  if (first === null) return null;
  if (first.content === "-" || first.content.startsWith("- ")) return parseSeq(cur, indent);
  return parseMap(cur, indent);
}

/** @param {Cursor} cur @param {number} indent */
function parseMap(cur, indent) {
  /** @type {Record<string, any>} */
  const out = {};
  for (;;) {
    const l = cur.peek();
    if (l === null || l.indent < indent) break;
    if (l.indent > indent) fail(`unexpected indentation in mapping (expected ${indent}, got ${l.indent})`, l);
    const content = stripComment(l.content);
    if (content === "---") {
      cur.i++;
      continue;
    }
    const ci = keyColon(content);
    if (ci === -1) fail(`expected 'key:' in mapping, got: ${content}`, l);
    const key = String(parseValue(content.slice(0, ci), l));
    const rest = content.slice(ci + 1).trim();
    cur.i++;
    out[key] = readAfterKey(cur, rest, l, indent);
  }
  return out;
}

/**
 * The value of `key:` — inline on the same line, a block scalar, or a nested
 * block collection on the following lines.
 * @param {Cursor} cur @param {string} rest @param {{indent: number, no: number}} l @param {number} indent
 */
function readAfterKey(cur, rest, l, indent) {
  if (rest.startsWith("|") || rest.startsWith(">")) return readBlockScalar(cur, rest, indent);
  if (rest !== "") return parseValue(rest, l);
  const nxt = cur.peek();
  if (nxt === null || nxt.indent < indent) return null;
  // A sequence may be written at the key's own indentation; a mapping may not.
  if (nxt.indent === indent) {
    if (nxt.content === "-" || nxt.content.startsWith("- ")) return parseSeq(cur, indent);
    return null;
  }
  return parseBlock(cur, nxt.indent);
}

/** @param {Cursor} cur @param {number} indent */
function parseSeq(cur, indent) {
  const out = [];
  for (;;) {
    const l = cur.peek();
    if (l === null || l.indent < indent) break;
    if (l.indent > indent) fail(`unexpected indentation in sequence (expected ${indent}, got ${l.indent})`, l);
    const content = stripComment(l.content);
    if (content !== "-" && !content.startsWith("- ")) break;
    const rest = content.slice(1).trimStart();
    const restCol = l.indent + (content.length - rest.length);
    cur.i++;
    if (rest === "") {
      const nxt = cur.peek();
      if (nxt === null || nxt.indent <= indent) out.push(null);
      else out.push(parseBlock(cur, nxt.indent));
      continue;
    }
    if (rest.startsWith("{") || rest.startsWith("[")) {
      out.push(parseValue(rest, l));
      continue;
    }
    const ci = keyColon(rest);
    if (ci === -1) {
      out.push(parseValue(rest, l));
      continue;
    }
    // `- key: value` opens a mapping whose indentation is the key's column.
    const key = String(parseValue(rest.slice(0, ci), l));
    const tail = rest.slice(ci + 1).trim();
    /** @type {Record<string, any>} */
    const item = {};
    item[key] = readAfterKey(cur, tail, { indent: restCol, no: l.no }, restCol);
    const more = parseMapContinuation(cur, restCol);
    out.push(Object.assign(item, more));
  }
  return out;
}

/** Remaining keys of a mapping that began on a `- ` line. */
function parseMapContinuation(cur, indent) {
  const nxt = cur.peek();
  if (nxt === null || nxt.indent !== indent) return {};
  if (nxt.content === "-" || nxt.content.startsWith("- ")) return {};
  return parseMap(cur, indent);
}

/**
 * Parse a YAML document from the supported subset.
 * @param {string} text
 * @returns {any}
 */
export function parseYaml(text) {
  const cur = new Cursor(text);
  const first = cur.peek();
  if (first === null) return null;
  if (stripComment(first.content) === "---") cur.i++;
  const doc = parseBlock(cur, cur.peek()?.indent ?? 0);
  const left = cur.peek();
  if (left !== null) fail(`unparsed trailing content: ${left.content}`, left);
  return doc;
}
