// Restart advised on a DesignJet Z9 after a SOL print: what the interface shows, from the
// answer of GET /api/printers/z9-restart ({applies, advised, admin_password, restart}).

/** The states of a remote restart (services/z9_restart), and the codes of a failed one. */
export const RESTART_STATES = ['sending', 'restarting', 'done', 'unconfirmed', 'error'];
export const RESTART_ERRORS = ['auth_refused', 'unreachable', 'refused'];
/** Why the server refuses to start a restart (RestartRefused), besides freeglaz being busy
 *  (errors.<code> of printer_activity). */
export const RESTART_REFUSALS = ['not_z9', 'no_admin_password', 'unreachable', 'not_at_rest', 'restart_running'];

export function restartRunning(info) {
  return ['sending', 'restarting'].includes(info?.restart?.state);
}

/** The answer as a view shows it: the server keeps its last restart, however old; a view says
 *  only a restart it followed (seen running, or launched there), never a past one next to a new
 *  advice. ``followed``: the ids of the restarts this view followed. */
export function followedView(info, followed) {
  if (!info?.restart || restartRunning(info) || followed?.has(info.restart.id)) return info;
  return { ...info, restart: null };
}

/** The panel: while advised, while a restart runs, or after one followed (its outcome). */
export function panelShown(info) {
  return !!info?.applies && (!!info.advised || !!info.restart);
}

/** The banner (Print tab, chart printing): while advised or while a restart runs. */
export function bannerShown(info) {
  return !!info?.applies && (!!info.advised || restartRunning(info));
}

/** The panel's tone: ok once the advice is cleared by a restart that ended at rest. */
export function panelDone(info) {
  return !!info?.applies && !info.advised && info.restart?.state === 'done';
}

/** The i18n key of the last restart's line, and its values. */
export function restartLine(restart) {
  if (!restart || !RESTART_STATES.includes(restart.state)) return null;
  if (restart.state !== 'error') return { key: `z9_restart.state.${restart.state}`, values: {} };
  const code = RESTART_ERRORS.includes(restart.error_code) ? restart.error_code : 'refused';
  return { key: `z9_restart.state.error_${code}`, values: { message: restart.message || '' } };
}

/** The i18n key of a refused action: its own text, else the shared busy errors, else the message. */
export function refusalKey(err) {
  if (!err?.code) return null;
  return RESTART_REFUSALS.includes(err.code) ? `z9_restart.refusal.${err.code}` : `errors.${err.code}`;
}
