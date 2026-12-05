/**
 * The transition catalogue, in the words a user reads.
 *
 * Every row here mirrors one row of `src/pfs_planning/devices.py::DEVICE_LIBRARY`
 * — the `device_id`, the `family`, the measured risk columns, and the source
 * requirement. Nothing is invented: the risk levels are *measurements* from one
 * real film, so a row cannot be added here that has no row there.
 *
 * What this module adds is the half that library deliberately does not have: a
 * sentence a person can choose from. `devices.py` says
 * `occluder_kind=CLOTH, entry=FROM_FRAME_EDGE, freeze_risk=LOW`, which is exactly
 * right for a planner and useless in a picker. The user is not reading our code,
 * so the picker shows "A cloth swings across the lens and the next scene is
 * behind it" and keeps `cloth_billow` as the value it sends.
 *
 * Two things this file must never do:
 *
 *  1. **Withhold an option.** `confetti_particles` and `light_bloom` are the two
 *     `BANNED_DEVICE_FAMILIES` rows. They produce the cross-dissolve the owner
 *     rejected four times from four directions, so they carry the loudest warning
 *     in the product — and they are still selectable (`AC-M2-18`). We are not the
 *     model; a picker that hides a choice has decided for the person spending the
 *     money.
 *  2. **Claim a device fits *these* photos.** `requires_plain` says what a device
 *     needs to be honest, which is a fact about the device. Whether the two photos
 *     actually contain it is analysis output, and only the server has it — so that
 *     verdict arrives as an advisory after saving, never as a guess here.
 */

/** The one value that means "no device": a deliberate hard cut. */
export const HARD_CUT = null;

/**
 * A hard cut is a real choice, not the absence of one.
 *
 * The reference film cut twice in 24 clips — 8% — including the cut to black at
 * 0:36, so this is how a well-edited film of this kind actually behaves. It is
 * listed first because it is the only option that cannot fail: there is nothing
 * to generate between the two photos, so no dissolve, no dead hold and no frozen
 * tail is possible.
 */
export const HARD_CUT_OPTION = {
  device_id: HARD_CUT,
  family: "temporal",
  label: "A straight cut",
  description:
    "No transition at all. One photo's moment ends and the next begins — the way a film cuts between scenes.",
  requires_plain: "Nothing. Any two photos can be cut together.",
  risk_plain: "Nothing is generated between the two photos, so there is nothing here that can go wrong.",
  planner_proposes: true,
  identity_safe: true,
  dissolve_risk: "none",
  dead_hold_risk: "none",
  freeze_risk: "none",
};

/**
 * The ten devices the planner can propose, plus the two it never will.
 *
 * `family` matters to the user for one reason worth stating on screen: variety is
 * counted by family, not by device, because four variations of "a thing crosses
 * the lens" were rejected as one idea. So two options from the same family are
 * the same idea as far as the film is concerned.
 */
export const TRANSITION_OPTIONS = [
  {
    device_id: "whip_pan",
    family: "camera_motion",
    label: "The camera whips across",
    description:
      "The camera snaps sideways fast enough to blur everything, and comes to rest on the next scene. Someone in the first photo looks off-frame and the camera follows their eyeline.",
    requires_plain: "Someone visible in one of the two photos, to look towards where the camera goes.",
    risk_plain: "The best-measured join of the reference film was one of these: no dissolve, no dead hold, no frozen tail.",
    planner_proposes: true,
    identity_safe: false,
    dissolve_risk: "none",
    dead_hold_risk: "none",
    freeze_risk: "none",
  },
  {
    device_id: "cloth_billow",
    family: "object_occlusion",
    label: "A cloth swings past the lens",
    description:
      "A coat, an apron, a tablecloth or a curtain swings right across the camera, fills the frame, and the next scene is behind it as it clears.",
    requires_plain: "Something cloth-like visible in one of the two photos — a coat, an apron, a curtain, a tablecloth.",
    risk_plain: "A small chance the shot stops moving at the end, which reads as a freeze.",
    planner_proposes: true,
    identity_safe: true,
    dissolve_risk: "none",
    dead_hold_risk: "none",
    freeze_risk: "low",
  },
  {
    device_id: "liquid_flood_drain",
    family: "object_occlusion",
    label: "Something poured floods the frame",
    description:
      "Milk, water or coffee is poured towards the camera until it fills the whole frame, then drains away to reveal the next scene.",
    requires_plain: "Something pourable visible in one of the two photos — a jug, a carton, a glass, a bottle, a kettle.",
    risk_plain: "A small chance the shot stops moving at the end, which reads as a freeze.",
    planner_proposes: true,
    identity_safe: true,
    dissolve_risk: "none",
    dead_hold_risk: "none",
    freeze_risk: "low",
  },
  {
    device_id: "solid_object_past_lens",
    family: "object_occlusion",
    label: "A carried object passes in front of the camera",
    description:
      "Someone carries a crate, a tray or a box straight past the lens. It covers the frame for a moment and hands you to the next scene.",
    requires_plain: "Something being carried in one of the two photos — a tray, a crate, a box, a cake, a basket.",
    risk_plain:
      "The highest chance of the three occlusion options that the shot stops moving once the object has passed. Worth watching for on the first attempt.",
    planner_proposes: true,
    identity_safe: true,
    dissolve_risk: "none",
    dead_hold_risk: "none",
    freeze_risk: "high",
  },
  {
    device_id: "locked_element_wipe",
    family: "object_occlusion",
    label: "One thing stays put while everything else wipes across",
    description:
      "A sign, a logo or a label roll stays locked exactly where it is while the room behind it wipes across to the next scene.",
    requires_plain: "A sign, logo, emblem, badge or banner visible in one of the two photos.",
    risk_plain: "Nothing measured against it on the reference film.",
    planner_proposes: true,
    identity_safe: true,
    dissolve_risk: "none",
    dead_hold_risk: "none",
    freeze_risk: "none",
  },
  {
    device_id: "vapour_pass",
    family: "environment",
    label: "Steam or cloud rolls through",
    description:
      "Cold vapour off a chiller, steam off a pot, or cloud in the sky rolls across the frame and clears onto the next scene.",
    requires_plain: "Steam, smoke, mist, cloud or open sky visible in one of the two photos.",
    risk_plain:
      "Judged on how the cover builds up rather than on how bright it gets — a cloud interior is dimmer than cloth and that is correct. A moderate chance of the shot stopping at the end.",
    planner_proposes: true,
    identity_safe: false,
    dissolve_risk: "none",
    dead_hold_risk: "none",
    freeze_risk: "medium",
  },
  {
    device_id: "architectural_edge",
    family: "architectural",
    label: "Past a doorframe into the next room",
    description:
      "The camera travels past a doorframe, a pillar or a wall edge, and the next room opens up on the other side of it.",
    requires_plain: "A door, doorway, wall, pillar, window or corridor visible in one of the two photos.",
    risk_plain:
      "If the edge it passes is dark, the frame goes fully black for up to two thirds of a second. That happened once on the reference film and a person had to decide whether to keep it.",
    planner_proposes: true,
    identity_safe: false,
    dissolve_risk: "none",
    dead_hold_risk: "high",
    freeze_risk: "low",
  },
  {
    device_id: "walk_through",
    family: "continuous_travel",
    label: "Keep walking into the next room",
    description:
      "The camera does not cut at all — it simply keeps moving out of the first place and into the second, as one continuous walk.",
    requires_plain: "Two different indoor places, one in each photo. Two outdoor places cannot be joined by walking through a door.",
    risk_plain: "A small chance the shot stops moving once it arrives.",
    planner_proposes: true,
    identity_safe: true,
    dissolve_risk: "none",
    dead_hold_risk: "none",
    freeze_risk: "low",
  },
  {
    device_id: "zoom_out_reveal",
    family: "camera_motion",
    label: "Pull back from a small detail",
    description:
      "The camera starts tight on something round — a clock, a plate, a porthole, a lamp — and pulls back until the whole of the next scene is in view.",
    requires_plain: "Something round visible in one of the two photos — a clock, a plate, a wheel, a lamp, a porthole.",
    risk_plain: "A moderate chance the shot stops moving once it has pulled back.",
    planner_proposes: true,
    identity_safe: false,
    dissolve_risk: "none",
    dead_hold_risk: "none",
    freeze_risk: "medium",
  },
  {
    device_id: "scale_warp",
    family: "reality_warp",
    label: "The scene opens out into something bigger",
    description:
      "The camera pushes into a dense, colourful thing — a cake, a bouquet, packaging — and the next scene opens out of it, as if the small thing had become the whole room.",
    requires_plain: "Something dense and colourful in one of the two photos — a cake, flowers, fruit, balloons, a display.",
    risk_plain:
      "The only option the planner will propose that has any measured chance of reading as a fade rather than as a change of scene, plus a moderate chance of stopping at the end.",
    planner_proposes: true,
    identity_safe: false,
    dissolve_risk: "low",
    dead_hold_risk: "none",
    freeze_risk: "medium",
  },

  // -- the two that produce the effect the owner rejected four times ---------- //
  //
  // Kept selectable on purpose (`AC-M2-18`). Their warning is the loudest in the
  // product and it is still only a warning.
  {
    device_id: "confetti_particles",
    family: "particle",
    label: "Confetti or particles fill the frame",
    description:
      "Confetti, sparks or falling particles scatter across the frame between the two photos.",
    requires_plain: "Nothing in the photos — the particles are added.",
    risk_plain:
      "This is very likely to look like a PowerPoint cross-fade rather than a change of scene. Scattered particles never cover the frame completely, so both photos stay visible through each other and the eye reads that as blending.",
    planner_proposes: false,
    identity_safe: false,
    dissolve_risk: "high",
    dead_hold_risk: "none",
    freeze_risk: "none",
  },
  {
    device_id: "light_bloom",
    family: "effect",
    label: "Brighten into light and come back",
    description:
      "The picture blooms into bright light, and the next photo comes back out of it.",
    requires_plain: "Nothing in the photos — the light is added.",
    risk_plain:
      "This is very likely to look like a PowerPoint cross-fade rather than a change of scene. Light, colour and brightness all read as one picture blending into another, which is the single failure this whole approach exists to avoid.",
    planner_proposes: false,
    identity_safe: false,
    dissolve_risk: "high",
    dead_hold_risk: "none",
    freeze_risk: "none",
  },
];

/**
 * The two `BANNED_DEVICE_FAMILIES` rows, by device id.
 *
 * "Banned" is the library's word for "the planner will never propose this". It has
 * never meant the user may not pick it, and after the 2026-08-20 policy reversal
 * it must not: keep every detector, change only the verdict.
 */
export const DISSOLVE_FAMILIES = ["particle", "effect"];

/** Every option, hard cut first. The order the picker renders in. */
export const ALL_TRANSITION_OPTIONS = [HARD_CUT_OPTION, ...TRANSITION_OPTIONS];

/**
 * The option list for one film, from `Storyboard.devices`.
 *
 * The contract carries the library with the storyboard specifically so the editor
 * needs no second endpoint — *"it is **this** film's option list"* — and it is
 * authoritative about which devices exist, what each one's family and measured risks
 * are, and a `warning` in plain language authored by the section that owns the row.
 *
 * So the server decides *which* options there are and this file supplies the words
 * for the ones it recognises. A device the server has and this page does not still
 * appears, carrying the server's own warning: a picker that silently omits an option
 * the film supports is the same failure as hiding a banned one.
 *
 * The hard cut is prepended unconditionally. It is not a library row — a cut uses no
 * device — so no server list will ever contain it, and it must never be the one
 * option missing from the picker.
 *
 * @param {{device_id?: string, family?: string, warning?: string, banned?: boolean, identity_safe?: boolean, dissolve_risk?: string, dead_hold_risk?: string, freeze_risk?: string, requires?: string[]}[]} [serverDevices]
 */
export function transitionOptionsFor(serverDevices) {
  if (!Array.isArray(serverDevices) || serverDevices.length === 0) return ALL_TRANSITION_OPTIONS;
  const local = new Map(TRANSITION_OPTIONS.map((o) => [o.device_id, o]));
  return [
    HARD_CUT_OPTION,
    ...serverDevices.map((device) => {
      const words = local.get(device.device_id) ?? transitionOption(device.device_id);
      return {
        ...words,
        device_id: device.device_id,
        // The server's own facts win on every field it states: these are
        // measurements, and this file is a phrasebook rather than a second source.
        family: device.family ?? words.family,
        identity_safe: device.identity_safe ?? words.identity_safe,
        dissolve_risk: device.dissolve_risk ?? words.dissolve_risk,
        dead_hold_risk: device.dead_hold_risk ?? words.dead_hold_risk,
        freeze_risk: device.freeze_risk ?? words.freeze_risk,
        /**
         * `banned` means the planner will never propose it. It has never meant
         * unselectable, and `openapi.yaml` says so in capitals on the field itself.
         */
        planner_proposes: device.banned === true ? false : words.planner_proposes,
        /** The section's own wording, shown alongside ours rather than instead of it. */
        server_warning: device.warning ?? null,
        requires: device.requires ?? [],
      };
    }),
  ];
}

/**
 * Look up an option by device id. `null` is the hard cut, and an id this build has
 * never heard of returns a placeholder rather than `undefined` — a server that
 * grows a device before the web app does must not blank the row the user is
 * looking at.
 *
 * @param {string|null|undefined} deviceId
 * @param {any[]} [options] the film's list, when there is one
 */
export function transitionOption(deviceId, options = ALL_TRANSITION_OPTIONS) {
  if (deviceId === null || deviceId === undefined || deviceId === "") return HARD_CUT_OPTION;
  const found = options.find((o) => o.device_id === deviceId);
  if (found !== undefined) return found;
  return {
    device_id: deviceId,
    family: "unknown",
    label: deviceId,
    description: "This transition is newer than this page. It came from the server and is shown by its internal name.",
    requires_plain: "Not known here.",
    risk_plain: "Not known here — this page has no measurements for it.",
    planner_proposes: true,
    identity_safe: false,
    dissolve_risk: "unknown",
    dead_hold_risk: "unknown",
    freeze_risk: "unknown",
    unknown: true,
  };
}

/**
 * The loudest warning in the product, verbatim.
 *
 * Not assembled from the risk columns: this one is a statement about what happened
 * while making the reference film, and it is the reason this whole system prefers a
 * solid occluder in motion over anything that blends.
 */
export const DISSOLVE_WARNING =
  "This produces the cross-fade that was rejected four times while making the reference film, from four different " +
  "directions. Light, colour, brightness and scattered particles are all read by the eye as one picture blending " +
  "into another, not as a change of scene — which is the one thing this way of making a film exists to avoid. " +
  "It is still your choice, and it will be generated exactly as you asked.";

/**
 * Warnings about the *transition itself*, available before anything is saved.
 *
 * Deliberately narrow. These are properties of the device, not judgements about this
 * film: whether the two photos support the device, and whether the choice breaks a
 * variety or identity rule, are questions only the server can answer, and those
 * arrive as advisories on the clip and are shown beside these rather than replaced
 * by them.
 *
 * Two fields carry that distinction, and they are separate on purpose because they
 * answer different questions:
 *
 *  - **`about`** — what the finding is a statement about: `"device"` here, `"clip"`
 *    for a server advisory. This is what decides whether an **Understood** is owed:
 *    an objection to *this clip* is, a property of a transition the planner itself
 *    weighed is not.
 *  - **`source`** — who said it. `"server"` for a sentence that came down the wire,
 *    `"local"` for one this browser derived from the library. The same word the
 *    quote's `basis` uses, for the same reason: the user is entitled to know whether
 *    they are reading the server's judgement or ours (`AC-M2-13`).
 *
 * So the row authored by the section that owns the device is `source: "server"` —
 * it is their sentence, not ours — while still being `about: "device"`, so it
 * informs without demanding a click.
 *
 * @param {string|null} deviceId
 * @param {any[]} [options] the film's option list, when there is one
 * @returns {{rule_id: string, severity: string, message: string, about: "device", source: "server"|"local"}[]}
 */
export function localWarningsFor(deviceId, options = ALL_TRANSITION_OPTIONS) {
  const option = transitionOption(deviceId, options);
  /** @type {{rule_id: string, severity: string, message: string, about: "device", source: "server"|"local"}[]} */
  const out = [];

  // The wording the owning section authored for this row, when it sent one. Shown
  // first: it is about this device specifically and it is theirs, not ours.
  if (typeof option.server_warning === "string" && option.server_warning !== "") {
    out.push({ rule_id: "device", severity: "degrading", message: option.server_warning, about: "device", source: "server" });
  }

  if (DISSOLVE_FAMILIES.includes(option.family)) {
    out.push({ rule_id: "dissolve", severity: "blocking", message: DISSOLVE_WARNING, about: "device", source: "local" });
  }
  if (option.dissolve_risk === "low") {
    out.push({
      rule_id: "dissolve",
      severity: "degrading",
      message:
        `"${option.label}" has a measured chance of reading as a fade rather than as a change of scene. ` +
        "It is the only option outside the two above that does.",
      about: "device",
      source: "local",
    });
  }
  if (option.dead_hold_risk === "high") {
    out.push({
      rule_id: "dead_hold",
      severity: "degrading",
      message:
        `"${option.label}" went fully black for 0.67 seconds once on the reference film, when the edge it passed was dark. ` +
        "A person looked at that clip and chose to keep it; that is the same decision you are making here.",
      about: "device",
      source: "local",
    });
  }
  if (option.freeze_risk === "high") {
    out.push({
      rule_id: "freeze",
      severity: "degrading",
      message:
        `"${option.label}" has the highest measured chance of the shot stopping dead once the object has passed. ` +
        "A frozen tail is idle time, and 41% of one reference clip was frozen before anyone measured it.",
      about: "device",
      source: "local",
    });
  }
  if (option.unknown === true) {
    out.push({
      rule_id: "unknown_device",
      severity: "degrading",
      message:
        `"${option.device_id}" is newer than this page, so nothing here can tell you how it behaves. ` +
        "The server knows it; this browser does not.",
      about: "device",
      source: "local",
    });
  }
  return out;
}
