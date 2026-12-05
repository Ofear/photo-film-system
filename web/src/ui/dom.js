/**
 * A ~60-line DOM helper, in place of a framework.
 *
 * There is no bundler and no npm here, so the choice is between this and string
 * concatenation into `innerHTML`. This wins for one reason that matters more than
 * ergonomics: `text()` sets `textContent`, so a policy reason or a compiled
 * prompt containing `<` or `&` renders as the characters the engine wrote rather
 * than as markup. Gate A's whole job is showing text faithfully.
 */

/**
 * Create an element.
 * @param {string} tag `div`, `div.class`, `button.a.b`, `span#id.c`
 * @param {Record<string, any>|null} [attrs]
 * @param {...(Node|string|number|null|undefined|Array<any>)} children
 */
export function h(tag, attrs = null, ...children) {
  const [name, ...rest] = tag.split(/(?=[.#])/);
  const el = document.createElement(name || "div");
  for (const token of rest) {
    if (token.startsWith(".")) el.classList.add(token.slice(1));
    else if (token.startsWith("#")) el.id = token.slice(1);
  }
  for (const [key, value] of Object.entries(attrs ?? {})) {
    if (value === null || value === undefined || value === false) continue;
    if (key.startsWith("on") && typeof value === "function") el.addEventListener(key.slice(2).toLowerCase(), value);
    else if (key === "class") el.className = `${el.className} ${value}`.trim();
    else if (key === "dataset") Object.assign(el.dataset, value);
    else if (key === "text") el.textContent = String(value);
    else if (key === "html") throw new Error("raw html is not settable — use text() so engine wording renders verbatim");
    else if (value === true) el.setAttribute(key, "");
    else el.setAttribute(key, String(value));
  }
  append(el, children);
  return el;
}

/** @param {Node} el @param {any} children */
export function append(el, children) {
  for (const child of children.flat(Infinity)) {
    if (child === null || child === undefined || child === false) continue;
    el.appendChild(child instanceof Node ? child : document.createTextNode(String(child)));
  }
  return el;
}

/** A text node — the only way content enters the page. */
export function text(value) {
  return document.createTextNode(value === null || value === undefined ? "" : String(value));
}

/** Replace an element's children. */
export function render(el, ...children) {
  el.replaceChildren();
  return append(el, children);
}

/** `<dt>/<dd>` pairs from an object, skipping empty values. */
export function definitions(pairs) {
  const dl = h("dl.defs");
  for (const [label, value] of pairs) {
    if (value === null || value === undefined || value === "") continue;
    append(dl, [h("dt", { text: label }), h("dd", { text: value })]);
  }
  return dl;
}

/** A `<details>` block, collapsed by default. */
export function disclosure(summary, ...children) {
  return h("details.disclosure", null, h("summary", { text: summary }), ...children);
}

/** A severity/status pill. */
export function pill(label, kind = "neutral") {
  return h(`span.pill.pill-${kind}`, { text: label });
}
