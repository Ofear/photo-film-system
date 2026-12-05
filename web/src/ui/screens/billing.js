/**
 * Billing — balances, subscription, the ledger, and the pricing rule stated
 * plainly.
 *
 * The two balances are shown separately and explained, because the difference is
 * the thing users get wrong: authorisation uses `available` (settled minus open
 * reservations), and a job can be refused while the settled balance still looks
 * healthy. Presenting one number would make that refusal look like a bug.
 *
 * The billing rule is printed here too. Under full pass-through a user pays for
 * failed attempts, and the two cases we absorb are ours to disclose, not to bury.
 */

import { h, append, definitions, pill, disclosure } from "../dom.js";
import { screen } from "../components.js";
import { ENFORCEMENT_POINTS } from "../../domain/paywall.js";
import { GENERATION_OUTCOMES, ABSORB_CASES, CREDIT_MULTIPLIER, RETRY_BUDGET, MEASURED_RETRY_FACTOR } from "../../domain/cost.js";

/**
 * @param {{credits: any, ledger: any[], onTopUp: (c: number) => void, onSubscribe: () => void}} props
 */
export function billingScreen(props) {
  const { credits, ledger } = props;
  const sub = credits?.subscription ?? {};

  const el = screen("Credits and billing", "What you hold, what is committed, and what every generation cost.");

  append(el, [
    h("section.card", null, [
      h("h3", { text: "Balance" }),
      h("div.balances", null, [
        balance("Available", credits?.available ?? 0, "What a new job is authorised against — settled minus anything already reserved."),
        balance("Settled", credits?.settled ?? 0, "What you actually hold. Higher than available whenever a job is running."),
        balance("Reserved", credits?.open_reservations ?? 0, "Held for segments that have been approved but not yet generated. Released as each segment finishes."),
      ]),
      h("p.muted", {
        text: "A job is refused on `available`, never on `settled`. Checking the settled balance would let two jobs pass the same check and oversell the same credits.",
      }),
      h("div.actions", null, [
        h("button.primary", { text: "Top up 500 credits", onclick: () => props.onTopUp(500) }),
        sub.active === true ? null : h("button.primary", { text: "Start a subscription", onclick: props.onSubscribe }),
      ]),
    ]),

    h("section.card", null, [
      h("h3", { text: "Subscription" }),
      sub.active === true
        ? definitions([
            ["Plan", sub.plan],
            ["Monthly allowance", `${sub.monthly_allowance} credits`],
            ["Renews", sub.renews_at],
          ])
        : h("p.warn", { text: "No active subscription. Uploading, curation and the storyboard still work — generation does not." }),
    ]),

    h("section.card", null, [
      h("h3", { text: "How generation is priced" }),
      definitions([
        ["1 credit", "one second of 768P generation"],
        ["2K generation", `${CREDIT_MULTIPLIER["2k"]} credits per second`],
        ["Draft pass", "768P — cheaper attempts, which is why it is the default"],
        ["Attempts allowed per clip", `you choose, ${RETRY_BUDGET.min} to ${RETRY_BUDGET.max}`],
        ["Typical attempts per finished clip", `about ${MEASURED_RETRY_FACTOR}, measured`],
      ]),
      h("p", {
        text:
          "Every attempt that produces a video is charged, including one the quality checks then reject — a video was produced, and that is the risk you are buying. " +
          "The protection is the cap you set at the storyboard, which is disclosed as a ceiling before you approve.",
      }),
      disclosure("Exactly who pays, for every outcome", outcomeTable()),
      disclosure("Where the paywall is enforced", enforcementList()),
    ]),

    h("section.card", null, [
      h("h3", { text: "Ledger" }),
      h("p.muted", { text: "Append-only. Every generation writes a row, including the ones nobody was charged for." }),
      ledgerTable(ledger),
    ]),
  ]);
  return el;
}

function balance(label, value, note) {
  return h("div.balance", null, [
    h("span.balance-label", { text: label }),
    h("strong.balance-value", { text: `${value}` }),
    h("span.balance-note", { text: note }),
  ]);
}

/** The outcomes table of docs/06 §5.2, including the two absorbed cases. */
function outcomeTable() {
  const table = h("table.outcomes", null, [
    h("thead", null, h("tr", null, ["Outcome", "Vendor billed us", "You are charged", "Why"].map((c) => h("th", { text: c })))),
  ]);
  const body = h("tbody");
  for (const [name, row] of Object.entries(GENERATION_OUTCOMES)) {
    const charged = row.vendor_charged === true && !row.absorbed;
    const unreachable = row.reachable === false;
    append(body, [
      h("tr", { class: `${row.absorbed ? "absorbed" : ""}${unreachable ? " unreachable" : ""}` }, [
        h("td", { text: name.replace(/_/g, " ") }),
        h("td", { text: row.vendor_charged === true ? "yes" : "no" }),
        // An outcome that cannot occur is not shown as a live charge risk.
        h("td", null, unreachable ? pill("n/a", "neutral") : pill(charged ? "yes" : "no", charged ? "degrading" : "pass")),
        h("td", { text: unreachable ? `${row.note} — does not happen: ${row.unreachable_note}` : row.note }),
      ]),
    ]);
  }
  append(table, [body]);
  return h("div", null, [
    table,
    h("p.muted", {
      text: `There are exactly two cases we absorb rather than pass on (${ABSORB_CASES.map((c) => c.replace(/_/g, " ")).join(", ")}). Both are duplicates that OUR failure may have caused, not choices you made — so charging you for them would be indefensible.`,
    }),
  ]);
}

function enforcementList() {
  const list = h("ol.enforcement");
  for (const point of ENFORCEMENT_POINTS) {
    append(list, [h("li", null, [h("strong", { text: point.where }), h("span", { text: ` — ${point.check}` })])]);
  }
  return h("div", null, [list, h("p.muted", { text: "Three checks rather than one, because a single check is a single race away from overselling." })]);
}

function ledgerTable(ledger) {
  if (!ledger || ledger.length === 0) return h("p.muted", { text: "No rows yet." });
  const table = h("table.ledger", null, [
    h("thead", null, h("tr", null, ["When", "Kind", "Change", "Available after", "What for"].map((c) => h("th", { text: c })))),
  ]);
  const body = h("tbody");
  for (const row of ledger) {
    const delta = row.delta_credits ?? 0;
    append(body, [
      h("tr", null, [
        h("td", { text: String(row.ts ?? "").replace("T", " ").slice(0, 19) }),
        h("td", null, pill(row.kind, kindKind(row.kind))),
        h("td", { class: delta < 0 ? "negative" : delta > 0 ? "positive" : "", text: delta === 0 ? "0" : delta > 0 ? `+${delta}` : String(delta) }),
        h("td", { text: String(row.balance_after ?? "—") }),
        h("td", { text: [row.note, row.ref_id ? `(${row.ref_type} ${row.ref_id})` : null].filter((s) => s).join(" ") }),
      ]),
    ]);
  }
  append(table, [body]);
  return h("div.scroll-x", null, table);
}

function kindKind(kind) {
  if (kind === "consume") return "degrading";
  if (kind === "reserve") return "neutral";
  if (["grant", "subscription_topup", "refund", "release"].includes(kind)) return "pass";
  return "neutral";
}
