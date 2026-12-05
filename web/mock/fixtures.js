/**
 * Fixture data for the mock, shaped like the reference film: 23 clips in 4
 * segments, a photo set that contains genuine policy exclusions alongside party
 * shots, and QC numbers in the ranges that were actually measured.
 *
 * Every vocabulary string here is copied from the real pipeline rather than
 * invented — device families from `pfs_contracts.domain.enums.DeviceFamily`,
 * device ids from `pfs_planning.devices.DEVICE_LIBRARY`, exclusion reasons
 * verbatim from `pfs_policy/packs/dairyco-brand.yaml`, validation messages from
 * `pfs_contracts.validation.rules`, metric names from `pfs_qc.types.MetricName`.
 *
 * That matters for one specific reason: `docs/08 §7.4` names "S10 designing
 * screens the pipeline can't feed" as an expected failure of this section. A
 * mock with prettier strings than the real engine produces is how that happens.
 */

/** `DeviceFamily` values that a body clip may use (PARTICLE/EFFECT are banned). */
export const DEVICE_FAMILIES = [
  "object_occlusion",
  "camera_motion",
  "environment",
  "continuous_travel",
  "architectural",
  "reality_warp",
];

/** Hard cuts are the one use of the TEMPORAL family. */
export const HARD_CUT_FAMILY = "temporal";

/** device_id -> family, from `pfs_planning.devices.DEVICE_LIBRARY`. */
export const DEVICES = {
  whip_pan: "camera_motion",
  zoom_out_reveal: "camera_motion",
  cloth_billow: "object_occlusion",
  liquid_flood_drain: "object_occlusion",
  solid_object_past_lens: "object_occlusion",
  locked_element_wipe: "object_occlusion",
  vapour_pass: "environment",
  architectural_edge: "architectural",
  walk_through: "continuous_travel",
  scale_warp: "reality_warp",
};

/**
 * The beat table. One line per clip in the words a person would use — this is
 * the column the real user asked for by name.
 *
 * `duration_s` is *generation* length, not finished runtime: assembly trims the
 * shared frame at every join, so 23 clips of 5-6s become a ~166s film.
 * Durations stay <= 6s because the freeze failure is idle time (`CLAUDE.md`
 * rule 5).
 */
const BEATS = [
  // Segment 1 — arrival at the plant
  ["opener", 5, "walk_through", "The gate slides open and the morning shift walks in together"],
  ["body", 5, "cloth_billow", "A white coat swings across the lens and the line floor is behind it"],
  ["body", 6, "architectural_edge", "The doorframe passes and the bottling hall opens up"],
  ["body", 5, "solid_object_past_lens", "A crate carried past the camera hands us to the filling line"],
  ["body", 5, "whip_pan", "The pan follows a bottle down the line to the packers"],
  ["body", 6, "vapour_pass", "Cold vapour rolls off the chiller and clears onto the cold store"],
  // Segment 2 — the people
  ["hard_cut", 5, "locked_element_wipe", "Cut. The shift board wipes across to the break room"],
  ["body", 5, "cloth_billow", "An apron lifts past the lens; two colleagues are laughing behind it"],
  ["body", 6, "walk_through", "We follow her through the corridor to the lab bench"],
  ["body", 5, "zoom_out_reveal", "Pull back from the pipette to the whole quality team at the bench"],
  ["body", 5, "solid_object_past_lens", "A tray of samples crosses the frame into the tasting room"],
  ["body", 6, "architectural_edge", "Past the glass partition into the packing floor"],
  // Segment 3 — the product, handled with care
  ["hard_cut", 5, "locked_element_wipe", "Cut. The label roll wipes us onto the dairy bench"],
  ["body", 5, "liquid_flood_drain", "Milk pours into the glass, fills the frame, and drains to the cheese board"],
  ["body", 6, "cloth_billow", "A cloth is drawn off the tray and the platter is set down"],
  ["body", 5, "walk_through", "She carries the platter through to the long table"],
  ["body", 5, "whip_pan", "The pan sweeps the table as the last dishes are placed"],
  ["body", 6, "vapour_pass", "Steam off the pot clears onto the family already seated"],
  // Segment 4 — the table and the wish
  ["hard_cut", 5, "locked_element_wipe", "Cut. The tablecloth edge wipes to the full table"],
  ["body", 5, "zoom_out_reveal", "Pull back from the honey dish to everyone raising a glass"],
  ["body", 6, "walk_through", "We move down the table past each face turning to the toast"],
  ["body", 5, "scale_warp", "The table opens out until the whole hall is one long table"],
  ["end_card", 6, "cloth_billow", "The cloth settles and the New Year greeting rests on it"],
];

/** Segment boundaries sit at the natural hard cuts (AC-M1-02). */
const SEGMENT_SIZES = [6, 6, 6, 5];

/** Occluder shapes per device, in the planner's structural vocabulary. */
const OCCLUDERS = {
  cloth_billow: { kind: "cloth", source_object: "white coat", entry: "from_frame_left", brightness_class: "bright" },
  liquid_flood_drain: { kind: "liquid", source_object: "poured milk", entry: "from_frame_bottom", brightness_class: "bright" },
  solid_object_past_lens: { kind: "solid", source_object: "carried crate", entry: "from_frame_right", brightness_class: "mid" },
  locked_element_wipe: { kind: "solid", source_object: "label roll", entry: "from_frame_edge", brightness_class: "mid" },
  vapour_pass: { kind: "vapour", source_object: "chiller vapour", entry: "from_frame_top", brightness_class: "bright" },
  architectural_edge: { kind: "architectural", source_object: "doorframe", entry: "camera_travel", brightness_class: "dark" },
  walk_through: { kind: "none", source_object: "", entry: "camera_travel", brightness_class: "mid" },
  whip_pan: { kind: "motion_blur", source_object: "", entry: "camera_motion", brightness_class: "mid" },
  zoom_out_reveal: { kind: "none", source_object: "", entry: "camera_motion", brightness_class: "mid" },
  scale_warp: { kind: "none", source_object: "", entry: "camera_motion", brightness_class: "mid" },
};

/**
 * A compiled prompt in the shape S5 actually emits: named action per visible
 * person, an occluder in motion for a scene change, and an explicit no-hold
 * clause — never "settles exactly into the composition of the final reference
 * image", the sentence that caused every freeze (`CLAUDE.md` rule 5).
 */
function compiledPrompt(beat, device, occluder, durationS) {
  const move =
    occluder.kind === "none"
      ? `The camera travels continuously: ${beat.toLowerCase()}.`
      : `A ${occluder.brightness_class} ${occluder.kind} — the ${occluder.source_object || "occluder"} — enters ${String(occluder.entry).replace(/_/g, " ")} in motion and covers the full frame, then clears.`;
  return [
    `${durationS}s, 2560x1440. ${beat}.`,
    move,
    "Each visible person continues one named action throughout: she keeps walking, he keeps stacking, they keep talking without words.",
    "Motivate the look with an eyeline rather than a line of dialogue.",
    "Continuous motion for the entire duration. Do not hold, do not slow to a stop, do not settle on a final composition.",
    `Chain from the previous clip's real last frame (device ${device}).`,
  ].join(" ");
}

/** The 23-clip route, as `ClipPlan[]`. */
export function buildRoute() {
  return BEATS.map(([role, duration, device, beat], i) => {
    const occluder = OCCLUDERS[device];
    const family = role === "hard_cut" ? HARD_CUT_FAMILY : DEVICES[device];
    return {
      clip_id: `clip_${String(i + 1).padStart(2, "0")}`,
      ordinal: i + 1,
      from_photo: `asset_${String(i + 1).padStart(3, "0")}`,
      to_photo: `asset_${String(i + 2).padStart(3, "0")}`,
      role,
      duration_s: duration,
      device_family: family,
      device_id: device,
      occluder,
      beat,
      compiled_prompt: compiledPrompt(beat, device, occluder, duration),
    };
  });
}

/** Segments, with clip ids grouped by the sizes above. */
export function buildSegments(route) {
  const segments = [];
  let at = 0;
  SEGMENT_SIZES.forEach((size, i) => {
    segments.push({ ordinal: i + 1, clip_ids: route.slice(at, at + size).map((c) => c.clip_id) });
    at += size;
  });
  return segments;
}

/**
 * Static (V1-V9) validation findings. Two on purpose: one overridable V7 so the
 * override path is exercisable, one V5 so the "justify a long clip" case shows.
 * V10/V11 are absent by design and the screen says why.
 */
export function buildValidation(route) {
  return [
    {
      rule_id: "V7",
      severity: "degrading",
      // `clip_id` names the subject explicitly. The message mentions two clips,
      // which is why reading the subject out of the prose was never safe.
      clip_id: "clip_15",
      message: `clip_15 reuses device family object_occlusion within 3 clips of clip_14 — device family must not repeat within 3 clips nor exceed 35% of the film`,
      suggested_repair: "swap clip_15 to a camera_motion or architectural device",
      overridden: false,
    },
    {
      rule_id: "V5",
      severity: "degrading",
      clip_id: "clip_03",
      message: `clip_03 duration over 5s must be justified by >=3 phases that fill it`,
      suggested_repair: "add a third phase, or shorten to 5s",
      overridden: false,
    },
    {
      // V12 is overridable (`pfs_contracts.validation.rules.OVERRIDABLE`), which the
      // HTTP contract's description omitted until S1 corrected it. Kept in the
      // fixture so the UI's V12 override box is actually exercised.
      rule_id: "V12",
      severity: "degrading",
      clip_id: "clip_09",
      message: `clip_09 descriptor "we follow her through the corridor to the lab bench" exceeds 8 words — planner-emitted strings must be short`,
      suggested_repair: "shorten the descriptor to 8 words or fewer",
      overridden: false,
    },
    {
      // No clip_id: a finding about the film as a whole. Renders above the table
      // rather than being guessed onto a row.
      rule_id: "V7",
      severity: "degrading",
      message: "device family object_occlusion covers 34% of the film, just inside the 35% limit",
      suggested_repair: "vary one more transition if another object_occlusion clip is added",
      overridden: false,
    },
  ];
}

/**
 * Policy packs that actually exclude something. **`default` is not among them.**
 *
 * `PolicyPack` now ships with `exclusion_topics=()` and `content_bans=()`: a fresh
 * pack excludes nothing. The old defaults carried eight exclusion topics, which
 * took one client's brand rules — Dairyco is a kosher dairy that did not want to
 * embarrass its staff — and made them platform law for everyone. These are presets
 * to be *chosen*, so the mock only applies them when the project names one.
 */
export const PACKS_WITH_EXCLUSIONS = ["celebration-film", "dairyco-brand"];

/** @param {string} packId */
export function packExcludes(packId) {
  return PACKS_WITH_EXCLUSIONS.includes(String(packId));
}

/**
 * The photo set, for a given policy pack.
 *
 * The reference folder genuinely held Memorial Day and memorial-ceremony photos
 * alongside party shots, which is why Gate A exists at all. What changed is the
 * default: with no pack chosen, nothing matches, so those photos are *selected*
 * with no flags and the human sees them in the film's photo set. That is the
 * honest consequence of not imposing one client's rules on everyone — and Gate A
 * is still where a person looks at the set and decides.
 *
 * @param {string} [packId]
 */
export function buildAssets(packId = "default") {
  /** @type {any[]} */
  const selected = [];
  for (let i = 1; i <= 24; i++) {
    selected.push({
      id: `asset_${String(i).padStart(3, "0")}`,
      thumbnail_url: `/mock-assets/thumb/asset_${String(i).padStart(3, "0")}.jpg`,
      people_count: (i % 5) + 1,
      faces_visible: i % 4 !== 0,
      setting: ["bottling hall", "break room", "lab bench", "packing floor", "long table"][i % 5],
      tone: "celebratory",
      quality_score: Number((0.72 + ((i * 7) % 23) / 100).toFixed(2)),
      policy_flags: [],
    });
  }

  const excluded = [
    {
      id: "asset_139",
      rule_id: "memorial",
      severity: "blocking",
      reason: "appears to be a memorial ceremony",
      tone: "ceremonial",
      setting: "memorial hall",
    },
    {
      id: "asset_140",
      rule_id: "remembrance",
      severity: "blocking",
      reason: "appears to be a remembrance or commemoration event",
      tone: "somber",
      setting: "memorial hall",
    },
    {
      id: "asset_141",
      rule_id: "holocaust",
      severity: "blocking",
      reason: "appears to be Holocaust remembrance content",
      tone: "somber",
      setting: "memorial hall",
    },
    {
      id: "asset_122",
      rule_id: "military_visit",
      severity: "blocking",
      reason: "appears to be a military visit or military content",
      tone: "neutral",
      setting: "forecourt",
    },
    {
      id: "asset_050",
      rule_id: "safety_drill",
      severity: "blocking",
      reason: "appears to be a safety or emergency drill",
      tone: "clinical",
      setting: "loading bay",
    },
    {
      id: "asset_052",
      rule_id: "sensitive_health_cause",
      severity: "blocking",
      reason: "appears to be a sensitive health-cause event",
      tone: "neutral",
      setting: "atrium",
    },
    {
      id: "asset_007",
      rule_id: "ceremony_somber",
      severity: "degrading",
      reason: "the tone reads as somber rather than celebratory",
      tone: "somber",
      setting: "auditorium",
    },
  ].map((e) => ({
    id: e.id,
    thumbnail_url: `/mock-assets/thumb/${e.id}.jpg`,
    people_count: 6,
    faces_visible: true,
    setting: e.setting,
    tone: e.tone,
    quality_score: 0.81,
    policy_flags: [{ rule_id: e.rule_id, severity: e.severity, reason: e.reason, auto_excluded: true }],
  }));

  // Excluded for quality/clustering, not policy: no flags, so no override is
  // needed to bring one back — just re-inclusion. These happen whatever pack is
  // chosen, because "too blurry to use" is not a content rule.
  const qualityExclusions = [
    {
      id: "asset_201",
      thumbnail_url: "/mock-assets/thumb/asset_201.jpg",
      people_count: 2,
      faces_visible: false,
      setting: "bottling hall",
      tone: "neutral",
      quality_score: 0.31,
      policy_flags: [],
    },
    {
      id: "asset_202",
      thumbnail_url: "/mock-assets/thumb/asset_202.jpg",
      people_count: 3,
      faces_visible: true,
      setting: "break room",
      tone: "celebratory",
      quality_score: 0.44,
      policy_flags: [],
    },
  ];

  // One flag with no reason text, so the "unexplained flag" path is exercisable:
  // the UI must refuse to invent an explanation for it.
  const unexplained = {
    id: "asset_203",
    thumbnail_url: "/mock-assets/thumb/asset_203.jpg",
    people_count: 4,
    faces_visible: true,
    setting: "forecourt",
    tone: "neutral",
    quality_score: 0.66,
    policy_flags: [{ rule_id: "competitor_brands", severity: "blocking", auto_excluded: true }],
  };

  if (!packExcludes(packId)) {
    // No pack chosen: nothing matches, so nothing is flagged. The photos a preset
    // would have caught are simply part of the set, un-flagged — visible to the
    // human at Gate A like any other photo.
    return {
      selected: [...selected, ...excluded.map(unflag), unflag(unexplained)],
      excluded: qualityExclusions,
    };
  }

  return { selected, excluded: [...excluded, ...qualityExclusions, unexplained] };
}

/** Same photo, no verdict attached. */
function unflag(asset) {
  return { ...asset, policy_flags: [] };
}

/**
 * QC metrics for an accepted clip, in the measured ranges: joins 2.6-3.7 and
 * brightness drift < 2.7 on the reference film (`docs/06`, `docs/10` AC-M1-03).
 */
export function passingMetrics(seed) {
  const jitter = (n) => Number((n + ((seed * 13) % 9) / 10).toFixed(2));
  return [
    { name: "join", value: jitter(2.6), threshold: 4.0, passed: true, severity: "blocking" },
    { name: "brightness_drift", value: jitter(1.1), threshold: 2.8, passed: true, severity: "degrading" },
    { name: "mean_motion", value: jitter(28), threshold: 15.0, passed: true, severity: "blocking" },
    { name: "dissolve", value: 0.02, threshold: 0.15, passed: true, severity: "blocking" },
    { name: "freeze", value: 0.0, threshold: 2.0, passed: true, severity: "degrading" },
  ];
}

/**
 * The failing clip. A frozen tail is the reference project's signature defect —
 * and it is the case that looks *fine* in a contact sheet, which is why the
 * escalation shows the number and not just the sheet.
 */
export function failingMetrics() {
  return [
    { name: "join", value: 3.1, threshold: 4.0, passed: true, severity: "blocking" },
    { name: "freeze", value: 2.7, threshold: 2.0, passed: false, severity: "degrading" },
    { name: "mean_motion", value: 9.4, threshold: 15.0, passed: false, severity: "blocking" },
    { name: "brightness_drift", value: 1.4, threshold: 2.8, passed: true, severity: "degrading" },
  ];
}

/** Escalation for the clip that hit the cap, with priced alternatives. */
export function buildEscalation(clipId) {
  return {
    clip_id: clipId,
    contact_sheet_url: `/mock-assets/contact-sheet/${clipId}.jpg`,
    explanation:
      "the last 2.7 seconds are frozen — the people stop moving and the shot holds until the end, " +
      "and the average motion over the clip is 9.4 against a floor of 15.0",
    options: [
      {
        device_family: "continuous_travel",
        description: "Walk the camera through instead of holding — travel fills the tail so there is nothing to freeze",
        credit_cost: 8,
      },
      {
        device_family: "camera_motion",
        description: "Whip pan out on the last beat, which ends the clip on movement rather than a held frame",
        credit_cost: 8,
      },
    ],
  };
}

/** Delivered renditions plus the editor project export. */
export function buildRenditions() {
  return [
    { resolution: "2560x1440", bitrate_kbps: 12000, codec: "h264", kind: "master", url: "/mock-assets/renders/master.mp4" },
    { resolution: "1920x1080", bitrate_kbps: 6000, codec: "h264", kind: "web", url: "/mock-assets/renders/web.mp4" },
    { resolution: "2560x1440", bitrate_kbps: 0, codec: "xml", kind: "editor_project", url: "/mock-assets/renders/film.kdenlive" },
  ];
}

// ---------------------------------------------------------------------------
// The storyboard editor's write-back (`AC-M2-17`)
// ---------------------------------------------------------------------------

/** The running order a route implies, as a chain of `from_photo`/`to_photo` pairs. */
export function photoOrder(route = []) {
  const order = [];
  const seen = new Set();
  for (const clip of route) {
    for (const id of [clip.from_photo, clip.to_photo]) {
      if (id === undefined || id === null || seen.has(id)) continue;
      seen.add(id);
      order.push(id);
    }
  }
  return order;
}

/** Are these two photos next to each other, in this direction? */
export function adjacentIn(order, fromPhoto, toPhoto) {
  const at = order.indexOf(fromPhoto);
  return at !== -1 && order[at + 1] === toPhoto;
}

/**
 * Re-plan the route for a user's order and choices.
 *
 * A mock of a *proposer*, so the two behaviours that matter to the screen are the
 * two it implements exactly:
 *
 *  - **The user's choice is used verbatim** — including `null` for a deliberate hard
 *    cut and including the two dissolve devices the planner itself would never
 *    propose. `chosen_by_user` records that the decision was theirs, so the
 *    storyboard can say "you chose this" rather than blaming the system for it.
 *  - **An objection is carried, never enforced.** A choice a rule dislikes comes back
 *    as an `advisories` entry on the clip, marked `overridden` when the user
 *    acknowledged it. That is `PlannedClip.advisories` doing the job
 *    `PlanningInfeasible` used to fail at: a warned proposal instead of a dead end.
 *
 * Where the user changed nothing, the previously-planned clip for that same pair is
 * reused verbatim, so an unedited join keeps the beat line and prompt it already had.
 *
 * @param {string[]} order
 * @param {any[]} previousRoute
 * @param {Map<string, {device_id: string|null, acknowledged?: boolean}>} choices
 */
export function replanRoute(order, previousRoute, choices = new Map()) {
  const before = new Map(previousRoute.map((c) => [`${c.from_photo}->${c.to_photo}`, c]));
  const route = [];

  for (let i = 0; i < order.length - 1; i++) {
    const fromPhoto = order[i];
    const toPhoto = order[i + 1];
    const key = `${fromPhoto}->${toPhoto}`;
    const previous = before.get(key) ?? null;
    const choice = choices.get(key) ?? null;

    if (choice === null && previous !== null) {
      route.push({ ...previous, ordinal: i + 1, clip_id: `clip_${String(i + 1).padStart(2, "0")}` });
      continue;
    }

    const deviceId = choice !== null ? (choice.device_id ?? null) : (previous?.device_id ?? "whip_pan");
    const durationS = previous?.duration_s ?? 5;
    const beat = previous?.beat ?? `${fromPhoto} to ${toPhoto}`;
    const occluder = deviceId === null ? null : (OCCLUDERS[deviceId] ?? { kind: "unknown", source_object: "", entry: "from_frame_edge", brightness_class: "mid" });
    const family = deviceId === null ? HARD_CUT_FAMILY : (DEVICES[deviceId] ?? BANNED_DEVICE_FAMILY_BY_ID[deviceId] ?? "unknown");

    route.push({
      clip_id: `clip_${String(i + 1).padStart(2, "0")}`,
      ordinal: i + 1,
      from_photo: fromPhoto,
      to_photo: toPhoto,
      role: deviceId === null ? "hard_cut" : (previous?.role ?? "body"),
      duration_s: durationS,
      device_family: family,
      device_id: deviceId,
      occluder,
      beat,
      compiled_prompt:
        deviceId === null
          ? `${durationS}s, 2560x1440. ${beat}. A straight cut: nothing is generated between these two photos.`
          : compiledPrompt(beat, deviceId, occluder, durationS),
      chosen_by_user: choice !== null,
      advisories: advisoriesFor(deviceId, choice),
    });
  }
  return route;
}

/** The two `BANNED_DEVICE_FAMILIES` rows, which `DEVICES` deliberately omits. */
const BANNED_DEVICE_FAMILY_BY_ID = {
  confetti_particles: "particle",
  light_bloom: "effect",
};

/**
 * What the server objects to about a chosen device.
 *
 * Only the objection the planner genuinely has and the browser cannot compute on
 * its own: these two families are the ones `DEVICE_LIBRARY` marks as never
 * proposable, and V1 is the rule about an occluder that blends rather than covers.
 * `overridden` follows the user's acknowledgement, exactly as the planner sets it.
 */
function advisoriesFor(deviceId, choice) {
  const family = BANNED_DEVICE_FAMILY_BY_ID[deviceId];
  if (family === undefined) return [];
  return [
    {
      rule_id: "V1",
      severity: "blocking",
      message:
        `the occluder for ${deviceId} is ${family === "particle" ? "scattered particles" : "light"}, which never covers the frame ` +
        "completely — both photos stay visible through each other and the join reads as a cross-fade rather than as a change of scene",
      suggested_repair: "use a solid opaque occluder in motion, or a straight cut",
      overridden: choice?.acknowledged === true,
    },
  ];
}

/**
 * `Storyboard.devices` — every transition the editor may offer for this film.
 *
 * Mirrors `pfs_planning.devices.DEVICE_LIBRARY` row for row, including the two
 * `BANNED_DEVICE_FAMILIES` rows. **They are in the list on purpose**: `banned` means
 * the planner will never propose one, and `openapi.yaml` says in capitals on that
 * field that it does not mean unselectable. A mock that filtered them out would let
 * the screen pass a test it would fail in production.
 *
 * `warning` is the plain-language line the owning section authors. The risk columns
 * are measurements from the reference film, not taste.
 */
export function buildDeviceOptions() {
  return [
    { device_id: "whip_pan", family: "camera_motion", occluder_kind: "motion_blur", identity_safe: false, banned: false, dissolve_risk: "none", dead_hold_risk: "none", freeze_risk: "none", requires: ["motivating_gesture"], warning: "" },
    { device_id: "cloth_billow", family: "object_occlusion", occluder_kind: "cloth", identity_safe: true, banned: false, dissolve_risk: "none", dead_hold_risk: "none", freeze_risk: "low", requires: ["fabric"], warning: "" },
    { device_id: "liquid_flood_drain", family: "object_occlusion", occluder_kind: "liquid", identity_safe: true, banned: false, dissolve_risk: "none", dead_hold_risk: "none", freeze_risk: "low", requires: ["liquid_source"], warning: "" },
    { device_id: "vapour_pass", family: "environment", occluder_kind: "vapour", identity_safe: false, banned: false, dissolve_risk: "none", dead_hold_risk: "none", freeze_risk: "medium", requires: ["vapour_source"], warning: "Judged on how the cover builds up, not on how bright it gets — a cloud interior is dimmer than cloth and that is correct." },
    { device_id: "solid_object_past_lens", family: "object_occlusion", occluder_kind: "solid", identity_safe: true, banned: false, dissolve_risk: "none", dead_hold_risk: "none", freeze_risk: "high", requires: ["held_object"], warning: "" },
    { device_id: "architectural_edge", family: "architectural", occluder_kind: "architectural_edge", identity_safe: false, banned: false, dissolve_risk: "none", dead_hold_risk: "high", freeze_risk: "low", requires: ["architectural_edge"], warning: "" },
    { device_id: "walk_through", family: "continuous_travel", occluder_kind: "architectural_edge", identity_safe: true, banned: false, dissolve_risk: "none", dead_hold_risk: "none", freeze_risk: "low", requires: ["two_interior_locations"], warning: "" },
    { device_id: "scale_warp", family: "reality_warp", occluder_kind: "solid", identity_safe: false, banned: false, dissolve_risk: "low", dead_hold_risk: "none", freeze_risk: "medium", requires: ["dense_colourful_object"], warning: "" },
    { device_id: "zoom_out_reveal", family: "camera_motion", occluder_kind: "solid", identity_safe: false, banned: false, dissolve_risk: "none", dead_hold_risk: "none", freeze_risk: "medium", requires: ["circular_element"], warning: "" },
    { device_id: "locked_element_wipe", family: "object_occlusion", occluder_kind: "solid", identity_safe: true, banned: false, dissolve_risk: "none", dead_hold_risk: "none", freeze_risk: "none", requires: ["lockable_emblem"], warning: "" },
    { device_id: "confetti_particles", family: "particle", occluder_kind: "particle", identity_safe: false, banned: true, dissolve_risk: "high", dead_hold_risk: "none", freeze_risk: "none", requires: [], warning: "Scattered particles never cover the frame completely, so this reads as a cross-fade. The planner will never propose it; it is still yours to choose." },
    { device_id: "light_bloom", family: "effect", occluder_kind: "light", identity_safe: false, banned: true, dissolve_risk: "high", dead_hold_risk: "none", freeze_risk: "none", requires: [], warning: "Light and brightness read as one picture blending into another. The planner will never propose it; it is still yours to choose." },
  ];
}
