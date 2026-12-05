/**
 * A ~90-line DOM stand-in, enough to execute the view layer under `node --test`.
 *
 * Why this exists: there is no browser and no test-DOM package available here
 * (npm is unreachable), so without it every screen module would be code that had
 * never once been run. It is not a browser and does not pretend to be — it does
 * not lay out, style, or dispatch real events. What it does give is the thing
 * worth having: proof that each screen builds its tree without throwing, and that
 * the words a user must read are present in the output.
 *
 * `textOf()` walks `textContent`, so an assertion about wording is an assertion
 * about what would actually be shown.
 */

class FakeNode {
  constructor(tag) {
    this.tagName = String(tag).toUpperCase();
    this.children = [];
    this.attributes = {};
    this.classList = new Set();
    this.listeners = {};
    this.dataset = {};
    this.style = {};
    this.parentNode = null;
    this._text = null;
  }

  get className() {
    return [...this.classList].join(" ");
  }
  set className(value) {
    this.classList = new Set(String(value).split(/\s+/).filter((c) => c !== ""));
  }

  get textContent() {
    if (this._text !== null) return this._text;
    return this.children.map((c) => c.textContent).join("");
  }
  set textContent(value) {
    this._text = String(value);
    this.children = [];
  }

  setAttribute(name, value) {
    this.attributes[name] = String(value);
    if (name === "class") this.className = value;
    if (name === "id") this.id = value;
  }
  getAttribute(name) {
    return this.attributes[name] ?? null;
  }
  addEventListener(type, fn) {
    (this.listeners[type] ??= []).push(fn);
  }
  appendChild(node) {
    node.parentNode = this;
    this.children.push(node);
    return node;
  }
  replaceChildren(...nodes) {
    this.children = [];
    for (const n of nodes) this.appendChild(n);
  }

  /** Fire a listener, as a click or an input would. */
  fire(type, event = {}) {
    for (const fn of this.listeners[type] ?? []) fn({ target: this, ...event });
  }

  /** Depth-first search by CSS-ish selector: `tag`, `.class`, `tag.class`. */
  queryAll(selector) {
    const [tag, ...classes] = selector.split(".");
    const matches = [];
    const visit = (node) => {
      const tagOk = tag === "" || node.tagName === tag.toUpperCase();
      const classOk = classes.every((c) => node.classList.has(c));
      if (tagOk && classOk) matches.push(node);
      for (const child of node.children) visit(child);
    };
    visit(this);
    return matches;
  }

  query(selector) {
    return this.queryAll(selector)[0] ?? null;
  }
}

class FakeText extends FakeNode {
  constructor(value) {
    super("#text");
    this._text = String(value);
  }
}

/** Install the shim on globalThis. Returns a teardown function. */
export function installFakeDom() {
  const byId = new Map();
  const document = {
    createElement: (tag) => new FakeNode(tag),
    createTextNode: (value) => new FakeText(value),
    getElementById: (id) => {
      if (!byId.has(id)) {
        const node = new FakeNode("div");
        node.id = id;
        byId.set(id, node);
      }
      return byId.get(id);
    },
  };
  const previous = { document: globalThis.document, Node: globalThis.Node, localStorage: globalThis.localStorage };
  globalThis.document = document;
  globalThis.Node = FakeNode;
  const store = new Map();
  globalThis.localStorage = {
    getItem: (k) => store.get(k) ?? null,
    setItem: (k, v) => void store.set(k, String(v)),
  };
  return () => Object.assign(globalThis, previous);
}

/** All visible text of a node, whitespace-collapsed. */
export function textOf(node) {
  return node.textContent.replace(/\s+/g, " ").trim();
}

export { FakeNode, FakeText };
