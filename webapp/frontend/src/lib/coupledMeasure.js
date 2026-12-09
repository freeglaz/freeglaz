// Print and measure (coupled measurement): one session prints a roll chart without its header
// and reads it with the printer's own spectrophotometer, on a DesignJet Z9 or Z9 Pro. Pure
// functions only: the backend stays the authority (preflight, refusals, exclusivity); the
// interface presents what it is told and never offers what the server would refuse.

// Codes the backend sends (lib/z9_client/coupled_page.preflight, services/coupled_measure),
// mirrored here so that each one has its text (checked by coupledMeasure.i18n.test.mjs).
export const REFUSAL_CODES = ['coupled_unsupported_model', 'no_paper_loaded', 'paper_mismatch',
  'not_on_roll', 'no_declared_mode', 'page_not_conform', 'page_too_wide'];
export const WARNING_CODES = ['cutter_enabled', 'jobs_queued', 'z9_restart_advised', 'host_may_sleep',
  'not_yet_proven', 'prints_after_last_print'];
export const UNPROVEN_ITEMS = ['chart_format', 'gloss_enhancer', 'long_stabilisation', 'second_session',
  'wider_roll'];
export const RESULTS = ['measured', 'not_sent', 'print_failed', 'measure_failed', 'indeterminate'];
// Refusals of the route itself (409), besides the preflight's.
export const ROUTE_CODES = ['coupled_refused', 'coupled_warnings_unconfirmed', 'chart_for_external_instrument',
  'session_active_other_chart', 'sol_session_in_progress', 'print_in_progress', 'calibration_in_progress',
  'restart_in_progress', 'chart_printed_coupled'];

// The steps shown while a session runs, in order.
export const STEPS = ['preparing', 'sending', 'printing', 'before_measure', 'measuring', 'saving', 'finishing'];

export const MAX_STAB_MINUTES = 24 * 60;          // as the route (0–1440)

const FAMILIES = ['z9', 'z9pro'];

/** The chart was printed for a coupled measurement (its last print): never measured on its own.
 *  Library entries carry ``printed_coupled``; a chart's detail carries its ``print_params``. */
export function printedCoupled(chart) {
  if (!chart) return false;
  return chart.printed_coupled === true || chart.existing?.printed_coupled === true
    || chart.print_params?.mode === 'coupled';
}

/** Print and measure is offered for a chart read by the built-in spectrophotometer, laid out
 *  for a roll, on a Z9 or a Z9 Pro (an unknown family leaves the decision to the server). */
export function coupledOffered(chart, family) {
  if (!chart || chart.layout === 'printtarg') return false;
  if (chart.media_source === 'sheet') return false;
  return family == null || FAMILIES.includes(family);
}

/** The plain print of a chart read by the built-in spectrophotometer: not on a Z9 Pro, which
 *  can only measure such a chart in the session that prints it. */
export function plainPrintOffered(chart, family) {
  return !(family === 'z9pro' && chart && chart.layout !== 'printtarg');
}

/** Chart formats for the built-in spectrophotometer: on a Z9 Pro, rolls only (coupled only). */
export function integratedFormats(formats, family) {
  const list = formats || [];
  return family === 'z9pro' ? list.filter((f) => f.is_roll) : list;
}

/** Minutes of colour stabilisation typed by the user: an integer in 0–1440, else null. */
export function parseStabMinutes(text) {
  const s = String(text ?? '').trim();
  if (!/^\d{1,4}$/.test(s)) return null;
  const n = Number(s);
  return n <= MAX_STAB_MINUTES ? n : null;
}

/** The step of a running session, from the job the server publishes
 *  (GET /charts/{id}/scan/status → job). */
export function stepOf(job) {
  const ph = String(job?.phase || '');
  if (ph === 'sending') return 'sending';
  if (ph.startsWith('print:')) return 'printing';
  if (ph === 'measure:SCANNING') return 'measuring';
  if (ph.startsWith('measure:')) return 'before_measure';
  if (ph === 'saving') return 'saving';
  if (ph === 'finishing') return 'finishing';
  return 'preparing';
}

/** How a session ended, for its message: ``{ result, tone, printed, saved }``.
 *  tone: ok | warn | error. */
export function outcomeOf(job) {
  if (!job || (job.state !== 'done' && job.state !== 'error')) return null;
  const result = RESULTS.includes(job.result) ? job.result : (job.state === 'done' ? 'measured' : 'indeterminate');
  const saved = !!job.ti3;
  const doubtful = job.row_check?.status === 'doubtful';
  const tone = result === 'measured' ? (doubtful || job.print_record_error ? 'warn' : 'ok')
    : result === 'not_sent' ? 'warn' : 'error';
  return { result, tone, printed: !!job.printed, saved, doubtful,
           restartAdvised: !!job.z9_restart_advised, rest: job.rest || null };
}

/** An estimated duration in seconds → { h, m } (minutes rounded up, at least 1). */
export function durationParts(seconds) {
  const total = Math.max(1, Math.ceil((Number(seconds) || 0) / 60));
  return { h: Math.floor(total / 60), m: total % 60 };
}

/** The warning codes to send with the go: every warning of the check the user has seen. */
export function warningCodes(check) {
  return (check?.warnings || []).map((w) => w.code);
}

/** One warning of the check, in the interface's language (the backend's text as a fallback). */
export function warningText(t, w) {
  if (w.code === 'not_yet_proven') {
    const items = (w.items || []).map((i) => t(`coupled.unproven.${i}`, { defaultValue: i })).join(', ');
    return t('coupled.warning.not_yet_proven', { items });
  }
  return t(`coupled.warning.${w.code}`, { defaultValue: w.text || w.code });
}
