/**
 * What the interface says about the file and how it is sent, both print paths (note 198).
 *
 * The facts the photographer needs are shown where they already are: dimensions,
 * resolution and depth under the preview, paper and profile on the paper card, settings in
 * the settings. The print path only changes how the values travel; that is one sentence
 * by the path's choice (`transmissionNote`), and the rest is in the technical details
 * (`detailsModel`), one organisation whose content follows the path.
 */

/** The file's resolution as written in it: one value when both axes agree (to the
 * hundredth), both otherwise; no thousands separator. null when unknown. */
export function ppiText(xppi, yppi, lang) {
  if (!(xppi > 0) || !(yppi > 0)) return null;
  const nf = new Intl.NumberFormat(lang, { maximumFractionDigits: 2, useGrouping: false });
  return Math.abs(xppi - yppi) < 0.005 ? nf.format(xppi) : `${nf.format(xppi)} × ${nf.format(yppi)}`;
}

/** The source as the preview read it (PrintPreview.source), both paths. */
export function sourceFacts(preview) {
  const s = preview?.source || {};
  return { bits: s.bits ?? null, xppi: s.xppi ?? null, yppi: s.yppi ?? null, unit: s.unit ?? null };
}

/** The model of the technical details: the path, the file's facts, and on PCL3GUI the
 * qualification state as one of 'qualified', 'on_sheet', 'not_qualified', 'incompatible',
 * 'pending'. */
export function detailsModel(preview, pdl, lang) {
  const src = sourceFacts(preview);
  const p = preview?.pcl3gui || null;
  const pcl3gui = pdl === 'PCL3GUI';
  let status = 'pending';
  if (p?.status === 'qualified') status = 'qualified';
  else if (p?.status === 'not_qualified') status = p.qualified_on_sheet ? 'on_sheet' : 'not_qualified';
  else if (p?.status === 'incompatible') status = 'incompatible';
  return { pcl3gui, bits: src.bits, unit: src.unit, ppiText: ppiText(src.xppi, src.yppi, lang), status };
}

/** The one sentence next to the print path's choice: how the values travel. Its i18n key
 * and parameters; the PCL3GUI raster is said at the file's own resolution, never
 * confused with the printer's rendering. */
export function transmissionNote(pdl, preview) {
  const src = sourceFacts(preview);
  if (pdl !== 'PCL3GUI') return { key: 'print.transmission_pdf', params: {} };
  const ppi = preview?.pcl3gui?.raster_ppi;
  const base = ppi ? 'print.transmission_pcl3gui' : 'print.transmission_pcl3gui_noppi';
  return { key: src.bits === 16 ? `${base}_16` : base, params: { ppi } };
}
