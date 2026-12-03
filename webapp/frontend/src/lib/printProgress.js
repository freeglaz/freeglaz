/**
 * Progress of a print job, both paths (note 198, P6): the step the worker is at, and a
 * percentage only when the work of that step is measured (``done`` of ``total`` rows or
 * bytes). Elsewhere the interface shows the step and the elapsed time, never a number
 * made up from fixed milestones.
 *
 * Steps (``JobEvent.data.step``, the lib's stage names): preparation on both paths
 * (init, validate), then PDF (pdf, preflight, prn) or PCL3GUI (raster, raster_check), then
 * transmission (send, sending). The end of the transmission is the job's DONE: the
 * printer then prints on its own, which the status bar follows.
 */
export const STEPS = ['init', 'validate', 'pdf', 'preflight', 'prn', 'raster', 'raster_check', 'send', 'sending'];

/** The step of an event, or null for an event without one. */
export function stepOf(ev) {
  const s = ev?.data?.step;
  return STEPS.includes(s) ? s : null;
}

/** The measured fraction of the step (0..1), or null when the step measures nothing. */
export function measuredFraction(ev) {
  const d = ev?.data;
  const done = Number(d?.done), total = Number(d?.total);
  if (!d || !Number.isFinite(done) || !Number.isFinite(total) || total <= 0 || d.done == null) return null;
  return Math.min(1, Math.max(0, done / total));
}

/** i18n key of a step's label (preparation before the first step is known). */
export function stepKey(step) {
  return `print.step_${STEPS.includes(step) ? step : 'init'}`;
}

/** 'preparation' or 'transmission'. */
export function phaseOf(step) {
  return step === 'send' || step === 'sending' ? 'transmission' : 'preparation';
}

/** Elapsed time, m:ss. */
export function formatElapsed(seconds) {
  const s = Math.max(0, Math.floor(seconds || 0));
  return `${Math.floor(s / 60)}:${String(s % 60).padStart(2, '0')}`;
}
