/**
 * Print preview issues, from the backend's structured answer (PrintPreview):
 * `can_print`, `blocking_issues` (messages that stop the print), `warnings` (non-blocking
 * notices) and the directional overflows of the geometry (`overflow_*_mm`, > 0 = the image
 * leaves the printable area). A blocked preview is "oversize" only when an overflow says so;
 * any other blocking reason (PCL3GUI scope, TIFF resolution, unavailable quantisation...)
 * is shown as such, never as "image too large".
 */
const SIDES = ['left', 'top', 'right', 'bottom'];

/** Directional overflows in mm (0 when absent). */
export function overflowOf(geometry) {
  const g = geometry || {};
  return Object.fromEntries(SIDES.map((s) => [s, Number(g[`overflow_${s}_mm`]) || 0]));
}

/** True when the geometry reports the image outside the printable area. */
export function hasOverflow(geometry) {
  const o = overflowOf(geometry);
  return SIDES.some((s) => o[s] > 0);
}

/** 'none' | 'oversize' | 'blocked' for a mapped preview ({fits, oversize}). */
export function blockKind(preview) {
  if (!preview || preview.fits) return 'none';
  return preview.oversize ? 'oversize' : 'blocked';
}
