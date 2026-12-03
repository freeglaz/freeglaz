/** The platform the interface runs on, for labels that differ (keyboard shortcuts). */

/** True on macOS (the desktop window or a browser there). */
export function isMac(nav = globalThis.navigator) {
  const p = nav?.userAgentData?.platform || nav?.platform || nav?.userAgent || '';
  return /mac/i.test(p);
}

/** The job queue's shortcut as the user types it: ⌘J on macOS, Ctrl+J elsewhere (App.jsx
 * accepts both modifiers). */
export function queueShortcut(nav = globalThis.navigator) {
  return isMac(nav) ? '⌘J' : 'Ctrl+J';
}
