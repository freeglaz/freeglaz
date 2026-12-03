/**
 * A conversion job as the interface shows it (note 198, P7).
 *
 * Steps (services/convert_jobs.STEPS): reading the profiles, the image's gamut (image-
 * aware), the abstract profile (freeglaz intents), preparing the transformation, filling
 * its table, applying it to the image, then handing it to Print. Only the table filling is
 * measured (collink -v); the rest shows activity and the elapsed time.
 */
export const CONVERT_STEPS = ['profiles', 'image_gamut', 'abstract', 'link_prepare', 'link_table', 'apply', 'register'];
const TERMINAL = new Set(['done', 'error', 'cancelled']);

export const isRunning = (job) => Boolean(job) && !TERMINAL.has(job.status);

/** The job's steps with their state: done, current or pending. */
export function convertStepRows(job) {
  const steps = (job?.steps || []).filter((s) => CONVERT_STEPS.includes(s));
  const i = steps.indexOf(job?.step);
  return steps.map((step, k) => ({
    step,
    state: job?.status === 'done' || k < i ? 'done' : k === i ? 'current' : 'pending',
  }));
}

/** i18n key and parameters of a conversion error (an HTTP refusal or a failed job). */
export function convertErrorText(t, exists, error) {
  const code = error?.code;
  const key = code ? `convert.error_${code}` : null;
  if (key && exists(key)) return t(key, error.params || {});
  return t('convert.error_generic');
}
