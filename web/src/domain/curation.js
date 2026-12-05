/**
 * Gate A — the curated set with explained flags.
 *
 * The rule that shapes this whole module: **the reason text travels with the
 * topic in the contract, and is rendered verbatim.** `PolicyFlag.reason` is
 * plain language written by the policy engine ("excluded - appears to be a
 * memorial ceremony"). This module never re-derives it from `rule_id`, never
 * paraphrases it, and never substitutes a generic string when it is missing.
 *
 * Why that matters more than it looks: an override the user cannot understand is
 * not a knowing act. Gate A exists because the reference photo folder held
 * Memorial Day and memorial-ceremony photos alongside party shots
 * (`CLAUDE.md` rule 8), and the user is the only one who can tell a
 * false positive from a true one — but only if they are told what was seen.
 */

/** Severities, worst first — the display order for a photo's flags. */
export const SEVERITY_ORDER = ["blocking", "degrading", "cosmetic"];

/** @param {{severity?: string}} flag */
function severityRank(flag) {
  const i = SEVERITY_ORDER.indexOf(flag?.severity ?? "cosmetic");
  return i === -1 ? SEVERITY_ORDER.length : i;
}

/**
 * A flag as the UI shows it. `reason` is passed straight through; the only thing
 * added is whether overriding it is a knowing act the user can take.
 *
 * @param {{rule_id?: string, severity?: string, reason?: string, auto_excluded?: boolean}} flag
 */
export function explainFlag(flag) {
  const reason = typeof flag?.reason === "string" ? flag.reason.trim() : "";
  return {
    rule_id: flag?.rule_id ?? null,
    severity: flag?.severity ?? "cosmetic",
    /** Verbatim from the contract. Empty means the engine sent none — say so. */
    reason,
    /**
     * Rendered when `reason` is absent. It states the gap instead of inventing
     * an explanation, because a plausible-sounding guess is worse than a blank:
     * the user would override it believing they had been told why.
     */
    display_reason:
      reason !== ""
        ? reason
        : `Excluded by rule ${flag?.rule_id ?? "(unnamed)"}, which sent no explanation. Do not override without checking the photo yourself.`,
    reason_missing: reason === "",
    auto_excluded: flag?.auto_excluded === true,
  };
}

/**
 * Group and explain a curation response for rendering.
 * @param {{selected?: any[], excluded?: any[]}} curation
 */
export function curationView(curation) {
  const selected = (curation?.selected ?? []).map((a) => assetView(a));
  const excluded = (curation?.excluded ?? []).map((a) => assetView(a));
  return {
    selected,
    excluded,
    selected_count: selected.length,
    excluded_count: excluded.length,
    /** Only these can be overridden back in — the rest were not policy calls. */
    overridable: excluded.filter((a) => a.blocking_flags.length > 0),
    /** Excluded for quality/clustering rather than policy: no override needed, just re-include. */
    excluded_without_policy: excluded.filter((a) => a.flags.length === 0),
    unexplained: excluded.filter((a) => a.flags.some((f) => f.reason_missing)),
  };
}

/** @param {any} asset */
export function assetView(asset) {
  const flags = (asset?.policy_flags ?? []).map(explainFlag).sort((a, b) => severityRank(a) - severityRank(b));
  return {
    ...asset,
    flags,
    blocking_flags: flags.filter((f) => f.severity === "blocking"),
    worst_severity: flags.length === 0 ? null : flags[0].severity,
    /** A one-line summary for the card, still using the engine's own words. */
    summary: flags.length === 0 ? null : flags.map((f) => f.display_reason).join(" · "),
  };
}

/**
 * Build the Gate A approval body.
 *
 * An override needs no written justification. `overrides[].justification` may be
 * empty, which means "understood" and is a complete answer — the contract says so
 * and the server no longer checks. What makes the decision attributable is the
 * actor and the timestamp, recorded either way; what someone typed does not.
 *
 * This function used to throw on a blank justification. It does not any more, and
 * the note is passed through as-is (trimmed) so a user who *wants* to write
 * something still can.
 *
 * @param {{
 *   reject?: boolean, reason?: string,
 *   includeAssetIds?: string[], excludeAssetIds?: string[],
 *   overrides?: {asset_id: string, rule_id: string, justification: string}[]
 * }} input
 */
export function buildCurationDecision(input = {}) {
  if (input.reject === true) {
    // A rejection needs to say what was wrong or re-curation has nothing to act
    // on; the contract records `reason` for exactly this.
    if ((input.reason ?? "").trim() === "") {
      throw new Error("rejecting Gate A requires a reason — re-curation has nothing to act on otherwise");
    }
    return { reject: true, reason: input.reason.trim() };
  }

  const overrides = input.overrides ?? [];
  const body = { reject: false };
  if (input.includeAssetIds?.length) body.include_asset_ids = input.includeAssetIds;
  if (input.excludeAssetIds?.length) body.exclude_asset_ids = input.excludeAssetIds;
  if (overrides.length) {
    body.overrides = overrides.map((o) => ({
      asset_id: o.asset_id,
      rule_id: o.rule_id,
      // Empty is valid and means "understood". Sent rather than omitted, so the
      // override itself is unambiguous.
      justification: String(o.justification ?? "").trim(),
    }));
  }
  return body;
}
