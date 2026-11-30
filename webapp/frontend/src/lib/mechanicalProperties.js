/**
 * Mechanical paper properties (pen-to-rib, drying time, star wheels, cutter): the DesignJet
 * Z9's, read and written back on the Z9 only (backend `printer_model.mechanical_edit_supported`
 * and the guards of routes/papers.py). Pure helpers, testable with plain node.
 *
 * Rules:
 *  - outside the Z9 (GET answers `supported: false`), none of the four fields is shown and
 *    nothing can be modified or restored;
 *  - on the Z9, a value the printer did not report stays `null`: it is never replaced by a
 *    form default, and the form cannot be applied until the initial read succeeded with
 *    every field present.
 */

export const MECHANICAL_EDIT_FAMILIES = Object.freeze(['z9']);
export const MECHANICAL_FIELDS = Object.freeze(['pen_to_rib', 'dry_time_factor', 'star_wheel_pos', 'cutter']);
export const DRY_TIME_FACTORS = Object.freeze([0, 50, 100, 150]);
/** i18n key of each field's label (used to name missing fields). */
export const FIELD_LABEL_KEYS = Object.freeze({
  pen_to_rib: 'modify_mechanical.pen_to_rib_label',
  dry_time_factor: 'modify_mechanical.dry_time_label',
  star_wheel_pos: 'modify_mechanical.star_wheels_label',
  cutter: 'modify_mechanical.cutter_label',
});

export function mechanicalEditable(family) {
  return MECHANICAL_EDIT_FAMILIES.includes(family);
}

/** Fields of a GET result the printer did not report (null or absent). */
export function missingFields(data) {
  return MECHANICAL_FIELDS.filter((f) => data?.[f] === null || data?.[f] === undefined);
}

/**
 * UI state of a GET /api/papers/{id}/mechanical-properties result:
 * 'loading' | 'error' | 'unsupported' | 'incomplete' | 'ready'.
 */
export function mechanicalState({ data, error, loading }) {
  if (loading) return 'loading';
  if (error) return 'error';
  if (!data) return 'loading';
  if (data.supported !== true || !mechanicalEditable(data.family)) return 'unsupported';
  return missingFields(data).length ? 'incomplete' : 'ready';
}

/** Initial form values: exactly what the printer reported, null otherwise (no default). */
export function formValuesFrom(data) {
  return {
    penToRib: data?.pen_to_rib ?? null,
    dryTimeFactor: Number.isInteger(data?.dry_time_factor) ? data.dry_time_factor : null,
    starWheels: data?.star_wheel_pos ?? null,
    cutter: typeof data?.cutter === 'boolean' ? data.cutter : null,
  };
}

export const EMPTY_FORM = Object.freeze({ penToRib: null, dryTimeFactor: null, starWheels: null, cutter: null });

/** Drying time choices: the four standard ones, plus the printer's own value when it is not
 *  one of them (kept as a choice so it can be preserved, never silently replaced). */
export function dryTimeOptions(current) {
  const opts = [...DRY_TIME_FACTORS];
  if (Number.isInteger(current) && !opts.includes(current)) opts.push(current);
  return opts;
}

/** POST body, or null when anything is missing (the form must not be applied). */
export function buildApplyBody(values, serial) {
  if (!serial || !values) return null;
  const { penToRib, dryTimeFactor, starWheels, cutter } = values;
  if (penToRib == null || !Number.isInteger(dryTimeFactor) || starWheels == null || typeof cutter !== 'boolean') {
    return null;
  }
  return {
    pen_to_rib: penToRib,
    dry_time_factor: dryTimeFactor,
    star_wheels_position: starWheels,
    cutter_enabled: cutter,
    expected_serial: serial,
  };
}

/** Restore body, or null without the serial of the read (the restore must not be sent). */
export function buildRestoreBody(serial) {
  return typeof serial === 'string' && serial.trim() ? { expected_serial: serial } : null;
}

/** The form can be applied only after a successful, complete read of a Z9 paper. */
export function canApply({ state, values, serial, applying }) {
  return state === 'ready' && !applying && buildApplyBody(values, serial) !== null;
}

/** Text of an API error whose `detail` may be a string or `{code, message}`. */
export function apiErrorText(detail, status) {
  if (typeof detail === 'string' && detail) return detail;
  if (detail && typeof detail === 'object' && detail.message) return detail.message;
  return `HTTP ${status}`;
}
