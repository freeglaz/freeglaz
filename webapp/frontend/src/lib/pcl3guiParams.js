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
  // No thousands separator: a resolution reads 1200, as everywhere else in freeglaz.
  const nf = new Intl.NumberFormat(lang, { maximumFractionDigits: 2, useGrouping: false });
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

// ─── Qualities and extra passes on the PCL3GUI path (C7) ───────────────────

const ALL_QUALITIES = ['HIGH', 'NORMAL', 'FAST'];
/** Qualities the PCL3GUI path offers, where the paper declares them. AUTOSELECT is not
 * offered while its PJL form is unknown (note 195, Q2); the Z9 declares no NORMAL. */
export const PCL3GUI_QUALITIES = ['HIGH', 'FAST'];

function declaredChoices(info) {
  return info?.printer_modes?.read ? (info.printer_modes.choices || []) : null;
}

/** Is (quality, Max Detail, extra passes) a mode the printer declares for the loaded
 * paper? null when its modes were not read. */
export function comboDeclared(info, quality, maxDetail, extraPasses = 'OFF') {
  const c = declaredChoices(info);
  if (!c) return null;
  return c.some((x) => x.quality === quality && x.max_detail === maxDetail
    && x.extra_passes === extraPasses);
}

/** Options of the Quality control. Unchanged on the PDF path. On PCL3GUI: HIGH and FAST,
 * each enabled when the paper declares it (HIGH alone, the qualified one, when the
 * printer's modes could not be read). A current choice the paper does not declare stays
 * shown, disabled: it is never replaced silently. `reason` is an i18n key suffix. */
export function qualityOptions(pdl, info, current) {
  if (pdl !== 'PCL3GUI') return ALL_QUALITIES.map((q) => ({ value: q, label: q }));
  const c = declaredChoices(info);
  const offered = c ? PCL3GUI_QUALITIES.filter((q) => c.some((x) => x.quality === q)) : ['HIGH'];
  const reason = c ? 'not_declared' : 'modes_not_read';
  return ALL_QUALITIES
    .filter((q) => PCL3GUI_QUALITIES.includes(q) || q === current)
    .map((q) => ({ value: q, label: q, disabled: !offered.includes(q),
      reason: offered.includes(q) ? null : reason }));
}

/** Show the extra passes switch: PCL3GUI only, when the paper declares extra passes for
 * the chosen quality and Max Detail, or when the switch is on (never hidden while on). */
export function extraPassesShown(advanced, info, quality) {
  if (advanced?.pdl !== 'PCL3GUI') return false;
  if (advanced.extraPasses) return true;
  return comboDeclared(info, quality, advanced.maxDetail ? 'ON' : 'OFF', 'ON') === true;
}

/** Extra passes sent to the backend: the switch on the PCL3GUI path, OFF otherwise (the
 * PDF path does not send them). */
export function backendExtraPasses(advanced) {
  return advanced?.pdl === 'PCL3GUI' && advanced.extraPasses ? 'ON' : 'OFF';
}

// ─── How far the qualification reaches (lot 186, freeglaz note 196) ────────

// No 'roll' reserve since the prints of 2/12 on the roll (note 196 §21).
const RESERVES = ['size', 'rows', 'copies', 'page_length'];

/** The reserves of the preview (PrintPreview.pcl3gui.reserves) as { key, params } for the
 * interface, numbers localised; unknown codes are dropped. Reasons for caution, never for
 * refusal: they complete the one PCL3GUI notice. */
export function reserveItems(info, lang) {
  const nf = new Intl.NumberFormat(lang);
  const m = new Intl.NumberFormat(lang, { maximumFractionDigits: 2 });
  return (info?.reserves || [])
    .filter((r) => RESERVES.includes(r?.code))
    .map((r) => ({
      code: r.code,
      // rows: the estimate before encoding against the longest row received, and, when
      // the raster is also wider than any printed, that too (lot 186: width and length apart).
      key: `print.pcl3gui_reserve_${r.code}${r.code === 'rows' && r.wider ? '_wider' : ''}`,
      params: {
        pw: nf.format(r.printed_width_px ?? 0), ph: nf.format(r.printed_rows ?? 0),
        // size: every raster printed with the combination, each on its own (never merged).
        printed: (r.printed_rasters || [[r.printed_width_px ?? 0, r.printed_rows ?? 0]])
          .map(([w, h]) => `${nf.format(w)} × ${nf.format(h)} px`).join(', '),
        w: nf.format(r.width_px ?? 0), h: nf.format(r.rows ?? 0),
        bytes: nf.format(r.row_bytes_estimate ?? 0), widest: nf.format(r.widest_printed_px ?? 0),
        longest: nf.format(r.longest_row_received ?? 0),
        m: m.format((r.page_length_mm ?? 0) / 1000),
        n: r.copies ?? 0,
      },
    }));
}
