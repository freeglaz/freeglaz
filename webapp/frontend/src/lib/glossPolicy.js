/**
 * One Gloss Enhancer policy for Convert and Print (note 198, §14).
 *
 * The Gloss Enhancer setting also chooses which of the paper's two resident profiles
 * (GE ON or GE OFF, two characterisations) the printer reads the file's values with.
 * Convert converts toward one of them; Print embeds the one of its setting. So the two
 * tabs follow the same rules, from the paper's capability:
 *
 *  - a paper the printer does not declare Gloss Enhancer-capable: off, control disabled;
 *  - otherwise the user's explicit Print choice, when there is one (kept, never replaced);
 *  - otherwise, for a file freeglaz converted for this paper, its conversion's setting
 *    (read from the file's provenance, not from a profile name);
 *  - otherwise on ("On the image"), as before.
 *
 * Convert starts from the setting the user would print with (the same rules, without a
 * file's conversion); a choice made in Convert is that conversion's own. An explicit
 * Print choice that differs from the file's conversion is kept and said, with a way to
 * take the conversion's setting. The ICC comparison of the preview is unchanged: a real
 * difference between the file's profile and the paper's is still reported.
 */

/** Print values: 'image' (On the image, PJL FULLPAGE) | 'off'. */
export const GLOSS_DEFAULT = 'image';

export function glossCapable(paper) {
  return paper?.gloss_enhancer_supported === true;
}

/** What the printer said about the Gloss Enhancer on this paper: 'supported', 'unsupported',
 * or 'unknown' when the capability could not be read (no answer is no proof that the paper
 * cannot take it). Without the backend's field: from the boolean, as before. */
export function glossCapability(paper) {
  const c = paper?.gloss_enhancer_capability;
  if (c === 'supported' || c === 'unsupported' || c === 'unknown') return c;
  if (paper?.gloss_enhancer_supported === true) return 'supported';
  return paper?.gloss_enhancer_supported === false ? 'unsupported' : 'unknown';
}

/** The help line by a Gloss Enhancer control the loaded paper does not allow, by its cause:
 * an unread capability is said as such, never as an incompatibility. */
export function glossUnavailableKey(paper) {
  return paper && glossCapability(paper) === 'unknown'
    ? 'print.gloss_enhancer_help_unknown' : 'print.gloss_enhancer_help_unsupported';
}

/** The Gloss Enhancer a converted file was converted for ('image' | 'off'), when it was
 * converted by freeglaz for this very paper; null otherwise. */
export function conversionGloss(provenance, paper) {
  if (provenance?.kind !== 'icc_conversion' || !provenance.gloss_enhancer) return null;
  if (!paper?.mediaid || provenance.paper?.id !== paper.mediaid) return null;
  return provenance.gloss_enhancer === 'FULLPAGE' ? 'image' : 'off';
}

/**
 * The Print setting: `value` (what is shown and sent), where it comes from (`source`:
 * unsupported | choice | conversion | default), the file's conversion setting if any,
 * and whether an explicit choice differs from it (`conflict`).
 *
 * `paper` is the mapped loaded paper (null before the status is read: the choice or the
 * default, as before); `choice` the user's explicit Print choice or null.
 */
export function glossState({ paper, choice = null, provenance = null }) {
  const conversion = conversionGloss(provenance, paper);
  if (paper && !glossCapable(paper)) {
    return { value: 'off', source: 'unsupported', conversion, conflict: false };
  }
  if (choice) {
    return { value: choice, source: 'choice', conversion,
      conflict: conversion != null && conversion !== choice };
  }
  if (conversion) return { value: conversion, source: 'conversion', conversion, conflict: false };
  return { value: GLOSS_DEFAULT, source: 'default', conversion: null, conflict: false };
}

/** Convert's starting value, backend vocabulary (FULLPAGE | OFF): the setting the user
 * would print with on this paper. Unknown capability: OFF, as Print. */
export function convertGlossDefault(paper, choice = null) {
  if (!glossCapable(paper)) return 'OFF';
  return (choice ?? GLOSS_DEFAULT) === 'image' ? 'FULLPAGE' : 'OFF';
}

/** Merge a change of the Print settings: a Gloss Enhancer value different from the one
 * shown becomes the user's explicit choice; otherwise the previous choice (or none) stays. */
export function mergeParams(prev, next, shownGloss) {
  return { ...next, gloss: next.gloss !== shownGloss ? next.gloss : prev.gloss };
}
