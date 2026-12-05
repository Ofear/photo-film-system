/**
 * Delivery — the renditions and the editor-project export.
 *
 * The editor project is called out rather than listed as a third file, because it
 * is the answer to the original complaint behind the whole system: *"those tiny
 * things make the work longer and not just put one after another and play."* A
 * user who still wants to adjust something should be able to open the film in an
 * editor rather than start again.
 */

import { h, append, definitions } from "../dom.js";
import { screen, ribbon } from "../components.js";
import { spendView } from "../../domain/cost.js";

const KIND_COPY = {
  master: {
    title: "Master",
    detail: "Full quality, for archiving and for any further editing.",
  },
  web: {
    title: "Web",
    detail: "Smaller file for sharing and playback.",
  },
  editor_project: {
    title: "Editor project",
    detail:
      "The whole film as a project file with every clip on the timeline at its cut point. Open it in an editor to change something without regenerating anything.",
  },
};

/**
 * @param {{job: any, renditions: any[], onBackToProgress: () => void}} props
 */
export function deliveryScreen(props) {
  const { job, renditions } = props;
  const spend = spendView(job?.spend);

  const el = screen("Delivery", "The film is assembled and encoded.", ribbon("delivery"));

  if (renditions.length === 0) {
    append(el, [
      h("section.card", null, [
        h("p", { text: "Nothing has been delivered yet — the film finishes assembling once every clip is accepted." }),
        h("div.actions", null, [h("button.ghost", { text: "Back to generation", onclick: props.onBackToProgress })]),
      ]),
    ]);
    return el;
  }

  const list = h("div.renditions");
  for (const r of renditions) {
    const copy = KIND_COPY[r.kind] ?? { title: r.kind, detail: "" };
    append(list, [
      h(`article.rendition.${r.kind === "editor_project" ? "editor" : "video"}`, null, [
        h("h4", { text: copy.title }),
        h("p.muted", { text: copy.detail }),
        definitions([
          ["Resolution", r.resolution],
          ["Codec", r.codec],
          ["Bitrate", r.bitrate_kbps > 0 ? `${r.bitrate_kbps} kbps` : null],
        ]),
        h("a.button.primary", { href: r.url, target: "_blank", rel: "noopener", text: `Open ${copy.title.toLowerCase()}` }),
      ]),
    ]);
  }

  append(el, [
    h("section.card", null, [h("h3", { text: "What you can take away" }), list]),
    h("section.card", null, [
      h("h3", { text: "What it cost" }),
      definitions([
        ["Credits spent", `${spend.consumed}`],
        ["Ceiling you approved", `${spend.ceiling}`],
        ["Unused and released", `${Math.max(0, spend.ceiling - spend.consumed)}`],
      ]),
      h("p.muted", {
        text: "Measured from the ledger, not estimated — every generation wrote a row, including the ones nobody was charged for.",
      }),
    ]),
  ]);
  return el;
}
