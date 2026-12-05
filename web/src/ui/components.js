/**
 * Shared pieces: the journey ribbon, the paywall panel, the cost line, the
 * QC-metric table, and the modal dialog.
 *
 * The ribbon and the paywall panel exist to make one product fact visible rather
 * than merely enforced: generation is paid, and the boundary sits after Gate B.
 * A user who can see the boundary coming is not surprised by a 402.
 */

import { h, append, definitions, pill, render } from "./dom.js";
import { JOURNEY, PAYWALL_AFTER_SCREEN } from "../domain/gates.js";
import { RETRY_BUDGET } from "../domain/cost.js";

/**
 * The attempt-cap selector.
 *
 * Shared rather than written twice. It moved here when the storyboard editor
 * gained its own approval path: the cap is the user's only protection under
 * attempt-based billing (`docs/06 §5.2 ①`), and two screens that offer it with
 * different words are two screens making different promises about the same number.
 *
 * @param {number} cap @param {(cap: number) => void} onChange
 */
export function capPicker(cap, onChange) {
  const caps = [];
  for (let n = RETRY_BUDGET.min; n <= RETRY_BUDGET.max; n++) {
    caps.push(
      h("label.cap-option", { class: n === cap ? "selected" : "" }, [
        h("input", {
          type: "radio",
          name: "cap",
          value: String(n),
          checked: n === cap,
          onchange: () => onChange(n),
        }),
        h("span.cap-n", { text: `${n} attempt${n === 1 ? "" : "s"}` }),
        h("span.cap-note", {
          text:
            n === 1
              ? "cheapest, but a clip that fails once stops for your decision"
              : n === RETRY_BUDGET.default
                ? "recommended — matches the measured retry rate"
                : "most likely to finish unattended, and the most it can cost",
        }),
      ]),
    );
  }
  return h("div.cap-picker", { role: "radiogroup", "aria-label": "Attempts allowed per clip" }, caps);
}

/** The step ribbon, with the paid boundary drawn into it. */
export function ribbon(currentScreen) {
  const bar = h("nav.ribbon", { "aria-label": "Progress through the film" });
  JOURNEY.forEach((step, i) => {
    const state = step.screen === currentScreen ? "current" : "";
    append(bar, [
      h(`div.step.${step.free ? "free" : "paid"}`, { class: state }, [
        h("span.step-index", { text: String(i + 1) }),
        h("span.step-title", { text: step.title }),
        h("span.step-tag", { text: step.free ? "free" : "paid" }),
      ]),
    ]);
    if (step.screen === PAYWALL_AFTER_SCREEN) {
      append(bar, [
        h("div.paywall-marker", { title: "Free access ends here. Everything before this point costs you nothing." }, [
          h("span.paywall-line"),
          h("span.paywall-label", { text: "payment starts" }),
        ]),
      ]);
    }
  });
  return bar;
}

/**
 * The paywall panel. Rendered from an `explainPaywall` result, so the words and
 * the exact top-up figure come from one place.
 *
 * @param {any} explained
 * @param {{onTopUp?: (credits: number) => void, onSubscribe?: () => void}} handlers
 */
export function paywallPanel(explained, handlers = {}) {
  const panel = h("section.paywall-panel", { role: "note" }, [
    h("h3", { text: explained.title }),
    h("p", { text: explained.detail }),
    definitions([
      ["Needed", `${explained.required_credits} credits`],
      ["Available", `${explained.available_credits} credits`],
      ["Shortfall", explained.shortfall_credits > 0 ? `${explained.shortfall_credits} credits` : null],
    ]),
  ]);
  const action =
    explained.action.kind === "subscribe"
      ? h("button.primary", { text: explained.action.label, onclick: () => handlers.onSubscribe?.() })
      : h("button.primary", { text: explained.action.label, onclick: () => handlers.onTopUp?.(explained.action.credits) });
  append(panel, [h("div.actions", null, action)]);
  return panel;
}

/** The two figures a user agrees to, always together. */
export function costLine(quote) {
  return h("div.cost-line", null, [
    h("div.cost-figures", null, [
      figure("Expected", quote.expected_credits, "at the measured retry factor"),
      figure("Ceiling", quote.ceiling_credits, "worst case at your attempt cap"),
      quote.currency_estimate ? figure("Roughly", quote.currency_estimate, "estimated retail") : null,
    ]),
    h("p.cost-note", { text: quote.basis_note ?? "" }),
  ]);
}

function figure(label, value, note) {
  return h("div.figure", null, [
    h("span.figure-label", { text: label }),
    h("strong.figure-value", { text: typeof value === "number" ? `${value} credits` : String(value) }),
    h("span.figure-note", { text: note }),
  ]);
}

/** QC metrics as a table of numbers — never as a verdict word alone. */
export function metricTable(metrics) {
  if (!metrics || metrics.length === 0) return h("p.muted", { text: "No measurements yet." });
  const table = h("table.metrics", null, [
    h("thead", null, h("tr", null, ["Metric", "Value", "Threshold", ""].map((c) => h("th", { text: c })))),
  ]);
  const body = h("tbody");
  for (const m of metrics) {
    append(body, [
      h("tr", { class: m.passed === false ? "failed" : "" }, [
        h("td", { text: m.name }),
        h("td", { text: String(m.value) }),
        h("td", { text: String(m.threshold ?? "—") }),
        h("td", null, pill(m.passed === false ? (m.severity ?? "failed") : "pass", m.passed === false ? severityKind(m.severity) : "pass")),
      ]),
    ]);
  }
  return append(table, [body]);
}

export function severityKind(severity) {
  return severity === "blocking" ? "blocking" : severity === "degrading" ? "degrading" : "neutral";
}

/**
 * A modal. Returns a `close` function; the caller owns what happens on confirm,
 * because the confirm button's label is part of the disclosure (a dialog that
 * says "OK" where it should say "Spend 8 credits" is not a disclosure).
 */
export function dialog({ title, body, confirmLabel, onConfirm, confirmDisabled = false }) {
  const host = document.getElementById("dialog-host");
  const close = () => render(host);
  const panel = h("div.dialog", { role: "dialog", "aria-modal": "true", "aria-label": title }, [
    h("h3", { text: title }),
    h("div.dialog-body", null, body),
    h("div.actions", null, [
      h("button.ghost", { text: "Cancel", onclick: close }),
      h("button.primary", {
        text: confirmLabel,
        disabled: confirmDisabled,
        onclick: async () => {
          const keepOpen = await onConfirm();
          if (keepOpen !== true) close();
        },
      }),
    ]),
  ]);
  render(host, h("div.scrim", { onclick: close }), panel);
  return close;
}

/**
 * FastAPI's own error shape, which is **not** the contract's.
 *
 * `openapi.yaml` types every error as `violations`, and the mock only ever sends that. The real
 * `src/pfs_api/` sends it too for anything it raises itself — but a 401, a 404 and a request body
 * pydantic rejects come back as `{"detail": ...}`, framework-shaped: a string for the first two,
 * a list of `{loc, msg}` for the third. Without this the banner fell through to
 * `err.message` and told the user "getCuration failed: HTTP 401" while the server had said
 * "missing bearer token" — the one sentence that would have explained it, dropped.
 *
 * @param {unknown} body
 * @returns {string | null}
 */
function fastApiDetail(body) {
  const detail = body === null || typeof body !== "object" ? undefined : /** @type {any} */ (body).detail;
  if (typeof detail === "string") return detail;
  if (!Array.isArray(detail)) return null;
  return detail
    .map((item) => {
      const where = Array.isArray(item?.loc) ? item.loc.join(".") : "";
      const message = item?.msg ?? JSON.stringify(item);
      return where === "" ? String(message) : `${where}: ${message}`;
    })
    .join("\n");
}

/** A banner for an unexpected failure. Shows what the server said, verbatim. */
export function errorBanner(err) {
  const detail =
    err?.violations?.map((v) => `${v.rule_id}: ${v.message}`).join("\n") ??
    (typeof err?.body === "string" ? err.body : null) ??
    fastApiDetail(err?.body) ??
    err?.message ??
    String(err);
  return h("section.error-banner", { role: "alert" }, [h("strong", { text: "That did not work" }), h("pre", { text: detail })]);
}

/** A titled screen shell. */
export function screen(title, subtitle, ...children) {
  return h("section.screen", null, [
    h("header.screen-header", null, [h("h2", { text: title }), subtitle ? h("p.subtitle", { text: subtitle }) : null]),
    ...children,
  ]);
}

export function spinner(label) {
  return h("div.waiting", null, [h("span.spin", { "aria-hidden": "true" }), h("span", { text: label })]);
}
