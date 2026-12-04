/**
 * A job of the printer's queue as the interface shows it, the same for both print paths
 * (note 198, P9).
 *
 * - Name: the original document's name. freeglaz names its jobs "<name> (1 page) -
 *   freeglaz" (PDF) or "<name> PCL3GUI (1 page) - freeglaz" in the PJL; that suffix is
 *   freeglaz's own and is taken off for display, only when it is exactly that. The name
 *   the backend kept at submission (``display_name``, Unicode as uploaded) comes first.
 *   Other jobs keep their name as the printer gives it.
 * - Print path: said discreetly, from the printer's own PDL.
 * - Quality and passes recorded, copies asked for and reported, paper reported, status.
 * - Internal mode names (fast600dpi) and the PJL page asked go to the technical line.
 */
const FREEGLAZ_SUFFIX = /^(.*?)( PCL3GUI)? \((\d+) pages?\) - freeglaz$/;

/** { name, pcl3gui, pages } for a name freeglaz built, null for any other name. */
export function parseFreeglazName(name) {
  const m = typeof name === 'string' ? FREEGLAZ_SUFFIX.exec(name) : null;
  if (!m || !m[1].trim()) return null;
  return { name: m[1], pcl3gui: Boolean(m[2]), pages: Number(m[3]) };
}

/** The name shown for a job. */
export function jobDisplayName(job) {
  if (job?.display_name) return job.display_name;
  return parseFreeglazName(job?.name)?.name ?? job?.name ?? '';
}

/** The print path of a job ('PDF', 'PCL3GUI'), from the printer's PDL, or null. */
export function jobPath(job) {
  const p = (job?.pdl_name || '').toUpperCase();
  if (p === 'PCL3GUI') return 'PCL3GUI';
  if (p === 'PDF') return 'PDF';
  return null;
}

// The printer's quality words -> the interface's quality keys (one vocabulary, P5).
const QUALITY = { BEST: 'HIGH', HIGH: 'HIGH', NORMAL: 'NORMAL', FAST: 'FAST' };

/** i18n key of a quality as the printer reports it, or null when unknown. */
export function qualityKey(q) {
  const k = QUALITY[String(q || '').toUpperCase()];
  return k ? `print.quality_${k}` : null;
}

/** A length in mm for display, with the language's decimal separator. */
export function mm(n, lang) {
  return new Intl.NumberFormat(lang, { maximumFractionDigits: 1, useGrouping: false }).format(n);
}
