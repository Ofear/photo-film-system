/**
 * Project creation and upload.
 *
 * The rights attestation is blocking, not a checkbox to be defaulted on: the
 * contract records it as a ConsentRecord and rejects a false value. So the button
 * stays disabled until it is ticked, and the wording says what is being attested
 * rather than "I agree to the terms".
 *
 * The Drive note is also deliberate. `openapi.yaml` says a read-only Drive pull
 * "does not avoid processing: anchors are cropped and uploaded to the model API
 * regardless" — a user choosing Drive because it feels more private should be
 * told that it is not.
 */

import { h, append } from "../dom.js";
import { screen, ribbon, spinner } from "../components.js";

/**
 * @param {{
 *   project: any|null, waiting: boolean,
 *   draft: {name: string, attested: boolean, driveFolderId: string, files: File[]},
 *   onDraftChange: (patch: any) => void,
 *   onCreate: () => void, onUploadFiles: () => void, onAttachDrive: () => void,
 *   onContinue: () => void,
 * }} props
 */
export function uploadScreen(props) {
  const { project, waiting, draft } = props;

  if (project === null) {
    return screen(
      "Start a film",
      "Uploading, curation and the storyboard are free. Nothing is charged until you approve the storyboard.",
      ribbon("upload"),
      h("section.card", null, [
        h("label", null, [
          h("span", { text: "What is this film called?" }),
          h("input", {
            type: "text",
            value: draft.name,
            placeholder: "Rosh Hashana 2026",
            oninput: (e) => props.onDraftChange({ name: e.target.value }),
          }),
        ]),
        h("label.checkbox.attestation", null, [
          h("input", {
            type: "checkbox",
            checked: draft.attested,
            onchange: (e) => props.onDraftChange({ attested: e.target.checked }),
          }),
          h("span", {
            text:
              "I hold the rights to these photos and have consent from the people in them for a film like this. " +
              "This is recorded against the project with my name.",
          }),
        ]),
        h("div.actions", null, [
          h("button.primary", {
            text: "Create project",
            disabled: draft.name.trim() === "" || !draft.attested,
            onclick: props.onCreate,
          }),
        ]),
        draft.attested ? null : h("p.muted", { text: "The attestation is required — a film cannot be made from photos you cannot vouch for." }),
      ]),
    );
  }

  const el = screen("Photos", `${project.asset_count ?? 0} photos on “${project.name}”.`, ribbon("upload"));

  append(el, [
    h("section.card", null, [
      h("h3", { text: "Add photos" }),
      h("label", null, [
        h("span", { text: "Choose files from this device" }),
        h("input", {
          type: "file",
          multiple: true,
          accept: "image/*",
          onchange: (e) => props.onDraftChange({ files: [...e.target.files] }),
        }),
      ]),
      h("div.actions", null, [
        h("button.primary", {
          text: draft.files.length === 0 ? "Upload" : `Upload ${draft.files.length} photo${draft.files.length === 1 ? "" : "s"}`,
          disabled: draft.files.length === 0,
          onclick: props.onUploadFiles,
        }),
      ]),
    ]),

    h("section.card", null, [
      h("h3", { text: "Or pull a Google Drive folder" }),
      h("label", null, [
        h("span", { text: "Drive folder ID (read-only access)" }),
        h("input", {
          type: "text",
          value: draft.driveFolderId,
          placeholder: "1AbC…",
          oninput: (e) => props.onDraftChange({ driveFolderId: e.target.value }),
        }),
      ]),
      h("p.muted", {
        text:
          "Read-only, but it does not keep the photos on your side: anchors are cropped and uploaded to the video model either way. " +
          "Originals are deleted after the retention window.",
      }),
      h("div.actions", null, [
        h("button.primary", { text: "Attach folder", disabled: draft.driveFolderId.trim() === "", onclick: props.onAttachDrive }),
      ]),
    ]),

    waiting
      ? h("section.card", null, spinner("Reading orientation, de-duplicating, and cropping anchors."))
      : (project.asset_count ?? 0) > 0
        ? h("section.card", null, [
            h("p", { text: "Photos are in. Curation is next, and it is still free." }),
            h("div.actions", null, [h("button.primary", { text: "Review the curated set", onclick: props.onContinue })]),
          ])
        : null,
  ]);
  return el;
}
