/**
 * Print parameters around the PCL3GUI path (lot 187, freeglaz notes 194-195).
 *
 * Max Detail is one switch for both print paths, on by default as on the PDF path, and
 * independent of the file's resolution: a 1200 ppi file does not force it, and it does
 * not require a 1200 ppi file. The user's choice is sent as it is, qualified combination
 * or not; the preview says which.
 */

/** Max Detail sent to the backend: the user's switch, whatever the print path. */
export function backendMaxDetail(advanced) {
  return advanced?.maxDetail ? 'ON' : 'OFF';
}

// ─── PCL3GUI panel: facts of the preview (PrintPreview.pcl3gui) ─────────────

const STATUSES = ['qualified', 'not_qualified', 'incompatible'];

/** Status of the combination, as given by the backend ('pending' before any preview). */
export function pcl3guiStatus(info) {
  return STATUSES.includes(info?.status) ? info.status : 'pending';
}

/** The file's resolution as written in the TIFF: one value when both axes agree (to the
 * hundredth), both otherwise. Informative only: nothing is ever resampled. */
export function sourcePpiText(info, lang) {
  const [x, y] = info?.source_ppi || [];
  if (!(x > 0) || !(y > 0)) return null;
  const nf = new Intl.NumberFormat(lang, { maximumFractionDigits: 2 });
  return Math.abs(x - y) < 0.005 ? nf.format(x) : `${nf.format(x)} × ${nf.format(y)}`;
}

/** Bytes in decimal units (MB = 10^6 bytes, as the backend counts), localised. */
export function formatBytes(n, lang) {
  if (!(n >= 0)) return null;
  const [unit, div] = n >= 1e12 ? ['terabyte', 1e12] : n >= 1e9 ? ['gigabyte', 1e9]
    : n >= 1e6 ? ['megabyte', 1e6] : ['kilobyte', 1e3];
  const v = n / div;
  return new Intl.NumberFormat(lang, {
    style: 'unit', unit, unitDisplay: 'short', maximumFractionDigits: v < 10 ? 1 : 0,
  }).format(v);
}

/** A duration in seconds, rounded for display (seconds under 2 minutes, minutes above). */
export function formatDuration(s, lang) {
  if (!(s >= 0)) return null;
  if (s < 120) {
    return new Intl.NumberFormat(lang, { style: 'unit', unit: 'second', unitDisplay: 'short',
      maximumFractionDigits: 0 }).format(Math.max(1, Math.round(s)));
  }
  return new Intl.NumberFormat(lang, { style: 'unit', unit: 'minute', unitDisplay: 'short',
    maximumFractionDigits: 0 }).format(Math.round(s / 60));
}

/** Megapixels, localised, one decimal under 100. */
export function formatMegapixels(px, lang) {
  if (!(px >= 0)) return null;
  const v = px / 1e6;
  return new Intl.NumberFormat(lang, { maximumFractionDigits: v < 100 ? 1 : 0 }).format(v);
}
