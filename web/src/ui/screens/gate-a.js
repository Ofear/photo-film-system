/**
 * Gate A — curation review with explained flags.
 *
 * The screen exists because the reference photo folder held Memorial Day and
 * memorial-ceremony photos alongside party shots, and no automated curator should
 * ship a film unattended on that material (`CLAUDE.md` rule 8).
 *
 * Its one hard requirement: **every exclusion is explained in the engine's own
 * words, right next to the control that overrides it.** An override the user
 * cannot understand is not a knowing act — so the reason is printed on the card,
 * never hidden behind a tooltip.
 *
 * What is *not* required is prose back. Ticking "include anyway" is one deliberate
 * act and is the whole answer; an empty justification means "understood" and the
 * server accepts it as complete (`openapi.yaml`). The actor and the timestamp are
 * what make the decision attributable, and those are recorded either way.
 */

import { h, append, pill, disclosure } from "../dom.js";
import { screen, ribbon, spinner, severityKind } from "../components.js";
import { curationView, buildCurationDecision } from "../../domain/curation.js";

/**
 * @param {{
 *   curation: any, waiting: boolean,
 *   draft: {include: Set<string>, exclude: Set<string>, overrides: Record<string, {rule_id: string, justification: string}>, rejectReason: string},
 *   onDraftChange: (patch: any) => void,
 *   onApprove: (body: any) => void,
 *   onReject: (body: any) => void,
 * }} props
 */
export function gateAScreen(props) {
  const { curation, waiting, draft } = props;
  if (waiting || curation === null) {
    return screen("Gate A · curation", "Analysing your photos.", ribbon("gate-a"), spinner("Reading the photos — this is free, and you can come back to it."));
  }

  const view = curationView(curation);
  const overrideCount = Object.keys(draft.overrides).length;
  const notedCount = Object.values(draft.overrides).filter((o) => (o.justification ?? "").trim() !== "").length;

  const el = screen(
    "Gate A · curation",
    `${view.selected_count} photos selected, ${view.excluded_count} left out. Nothing here costs anything.`,
    ribbon("gate-a"),
  );

  append(el, [
    view.unexplained.length === 0
      ? null
      : h("section.card.warn-card", null, [
          h("h3", { text: `${view.unexplained.length} exclusion${view.unexplained.length === 1 ? "" : "s"} arrived without an explanation` }),
          h("p", {
            text: "The policy engine flagged these but sent no reason text. Check the photo yourself before overriding — we will not guess at a reason on its behalf.",
          }),
        ]),

    excludedSection(view, draft, props.onDraftChange),

    h("section.card", null, [
      h("h3", { text: "Selected" }),
      h("p", { text: "Roughly one photo per seven seconds of film. Remove any you would rather not see." }),
      grid(view.selected, (asset) => selectedCard(asset, draft, props.onDraftChange)),
    ]),

    h("section.card.decision", null, [
      h("h3", { text: "Your decision" }),
      overrideCount === 0
        ? null
        : h("p", {
            text:
              `${overrideCount} override${overrideCount === 1 ? "" : "s"} will be recorded against your name` +
              (notedCount === 0 ? "." : `, ${notedCount} with a note.`),
          }),
      h("div.actions", null, [
        h("button.primary", {
          text: "Approve this set and plan the film",
          // Nothing blocks approval here: an override is complete as soon as the
          // box is ticked, and there is no text to be missing.
          onclick: () =>
            props.onApprove(
              buildCurationDecision({
                includeAssetIds: [...draft.include],
                excludeAssetIds: [...draft.exclude],
                overrides: Object.entries(draft.overrides).map(([assetId, o]) => ({
                  asset_id: assetId,
                  rule_id: o.rule_id,
                  justification: o.justification,
                })),
              }),
            ),
        }),
      ]),
      h("hr"),
      h("div.reject-block", null, [
        h("h4", { text: "Or ask for a different set" }),
        h("p", { text: "Free — nothing is reserved before Gate B. Say what is wrong and curation runs again." }),
        h("label", null, [
          h("span", { text: "What should be different?" }),
          h("input", {
            type: "text",
            value: draft.rejectReason,
            placeholder: "e.g. too many posed group shots, I want candids from the floor",
            oninput: (e) => props.onDraftChange({ rejectReason: e.target.value }),
          }),
        ]),
        h("button.ghost", {
          text: "Reject and re-curate (free)",
          disabled: draft.rejectReason.trim() === "",
          onclick: () => props.onReject(buildCurationDecision({ reject: true, reason: draft.rejectReason })),
        }),
      ]),
    ]),
  ]);
  return el;
}

/**
 * The excluded set.
 *
 * The default policy pack is now **empty** — it excludes nothing and bans nothing,
 * because the old defaults took one client's brand rules and made them platform
 * law. So the ordinary case here is *no policy exclusions at all*, and that has to
 * read as a finished result rather than as a screen that failed to load or a step
 * that never ran. Hence three distinct empty states below, not one.
 */
function excludedSection(view, draft, onDraftChange) {
  const policyFlagged = view.excluded.filter((a) => a.flags.length > 0);
  const qualityOnly = view.excluded_without_policy;

  const card = h("section.card", null, [h("h3", { text: "Left out" })]);

  if (view.excluded.length === 0) {
    append(card, [
      h("p.ok", { text: "Nothing was left out. Every photo you uploaded is in the film." }),
      h("p.muted", {
        text:
          "Curation ran and had no reason to drop anything — no content rules are active on this project, " +
          "and nothing was a near-duplicate or too low quality to use.",
      }),
    ]);
    return card;
  }

  if (policyFlagged.length === 0) {
    // Photos were dropped, but nothing was *flagged*. Say which of the two it was.
    append(card, [
      h("p", {
        text: `${qualityOnly.length} photo${qualityOnly.length === 1 ? "" : "s"} left out for quality or near-duplication. No content rule flagged anything — this project has none active.`,
      }),
    ]);
  } else {
    append(card, [
      h("p", {
        text:
          `${policyFlagged.length} photo${policyFlagged.length === 1 ? "" : "s"} flagged by the content rules on this project, ` +
          "each with the engine's own wording below. Nothing here is final — tick any of them to include it anyway.",
      }),
    ]);
  }

  append(card, [grid(view.excluded, (asset) => excludedCard(asset, draft, onDraftChange))]);
  return card;
}

function grid(assets, renderCard) {
  const g = h("div.asset-grid");
  for (const asset of assets) append(g, [renderCard(asset)]);
  if (assets.length === 0) append(g, [h("p.muted", { text: "None." })]);
  return g;
}

function excludedCard(asset, draft, onDraftChange) {
  const blocking = asset.blocking_flags[0] ?? asset.flags[0] ?? null;
  const included = draft.include.has(asset.id);
  const card = h("article.asset-card.excluded", { class: included ? "re-included" : "" }, [
    thumb(asset),
    h("div.asset-body", null, [
      h("p.asset-id", { text: asset.id }),
      ...asset.flags.map((flag) =>
        h("div.flag", null, [
          h("div.flag-head", null, [pill(flag.rule_id ?? "flag", severityKind(flag.severity)), pill(flag.severity, severityKind(flag.severity))]),
          // Verbatim from the policy engine. Never re-derived from rule_id.
          h("p.flag-reason", { class: flag.reason_missing ? "reason-missing" : "", text: flag.display_reason }),
        ]),
      ),
      asset.flags.length === 0 ? h("p.muted", { text: `Left out for quality or similarity (score ${asset.quality_score}), not by policy.` }) : null,
      facts(asset),
      includeControl(asset, blocking, draft, onDraftChange),
    ]),
  ]);
  return card;
}

/**
 * Bringing a photo back. One tick either way — the difference is only that a
 * policy-flagged photo records an override against the flag, while one left out
 * for quality has no policy call to override. Neither asks for prose.
 */
function includeControl(asset, blocking, draft, onDraftChange) {
  const included = draft.include.has(asset.id);
  const isPolicy = asset.blocking_flags.length > 0;
  const wrap = h("div.include-control");

  append(wrap, [
    h("label.checkbox", null, [
      h("input", {
        type: "checkbox",
        checked: included,
        onchange: (e) => {
          const include = new Set(draft.include);
          const overrides = { ...draft.overrides };
          if (e.target.checked) {
            include.add(asset.id);
            if (isPolicy) overrides[asset.id] = { rule_id: blocking.rule_id, justification: overrides[asset.id]?.justification ?? "" };
          } else {
            include.delete(asset.id);
            delete overrides[asset.id];
          }
          onDraftChange({ include, overrides });
        },
      }),
      h("span", { text: isPolicy ? `Include anyway — override ${blocking?.rule_id ?? "the flag"}` : "Include this photo after all" }),
    ]),
  ]);

  if (included && isPolicy) {
    // Ticking the box above *is* the acknowledgement — it says "include anyway,
    // override this flag" in as many words, and one deliberate click is enough.
    // No written justification is required: an empty value means "understood" and
    // the server accepts it as complete. A note stays available for teams that
    // want one, off the main path.
    append(wrap, [
      h("p.ack-state", { text: `Understood — ${blocking?.rule_id ?? "the flag"} overridden, and this is recorded with your name.` }),
      disclosure(
        (draft.overrides[asset.id]?.justification ?? "") === "" ? "Add a note (optional)" : "Note added",
        h("label", null, [
          h("span", { text: "Anything you want recorded alongside this decision:" }),
          h("input", {
            type: "text",
            value: draft.overrides[asset.id]?.justification ?? "",
            placeholder: "e.g. this is the founders' anniversary, not a memorial — I was there",
            oninput: (e) =>
              onDraftChange({
                overrides: { ...draft.overrides, [asset.id]: { rule_id: blocking.rule_id, justification: e.target.value } },
              }),
          }),
        ]),
      ),
    ]);
  }
  return wrap;
}

function selectedCard(asset, draft, onDraftChange) {
  const removed = draft.exclude.has(asset.id);
  return h("article.asset-card", { class: removed ? "removed" : "" }, [
    thumb(asset),
    h("div.asset-body", null, [
      h("p.asset-id", { text: asset.id }),
      facts(asset),
      h("label.checkbox", null, [
        h("input", {
          type: "checkbox",
          checked: removed,
          onchange: (e) => {
            const exclude = new Set(draft.exclude);
            if (e.target.checked) exclude.add(asset.id);
            else exclude.delete(asset.id);
            onDraftChange({ exclude });
          },
        }),
        h("span", { text: "Leave this one out" }),
      ]),
    ]),
  ]);
}

function thumb(asset) {
  return h("img.thumb", { src: asset.thumbnail_url ?? "", alt: `photo ${asset.id}`, loading: "lazy", width: 320, height: 180 });
}

function facts(asset) {
  return disclosure(
    "What the analysis saw",
    h("ul.facts", null, [
      h("li", { text: `people: ${asset.people_count ?? "—"}` }),
      h("li", { text: `faces visible: ${asset.faces_visible === true ? "yes" : "no"}` }),
      h("li", { text: `setting: ${asset.setting ?? "—"}` }),
      h("li", { text: `tone: ${asset.tone ?? "—"}` }),
      h("li", { text: `quality: ${asset.quality_score ?? "—"}` }),
    ]),
  );
}
