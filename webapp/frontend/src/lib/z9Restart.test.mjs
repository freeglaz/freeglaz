/**
 * Restart advised on a DesignJet Z9 after a SOL print: what the interface shows.
 * Run: node webapp/frontend/src/lib/z9Restart.test.mjs
 */
import { bannerShown, followedView, panelDone, panelShown, refusalKey, restartLine, restartRunning } from './z9Restart.js';

let pass = 0, fail = 0;
function assert(cond, msg) { if (cond) { pass++; console.log(`  ✓ ${msg}`); } else { fail++; console.error(`  ✗ ${msg}`); } }

const advised = { since: '2026-12-09T10:00:00Z', boot_ref: 41 };
const info = (o) => ({ applies: true, advised: null, admin_password: true, restart: null, ...o });

console.log('Test 1 — when the panel and the banner show');
assert(!panelShown(null) && !bannerShown(null), 'nothing before the first answer');
assert(!panelShown({ applies: false, advised: null }) && !bannerShown({ applies: false }), 'nothing on a Z9 Pro or without a printer');
assert(!panelShown(info({})) && !bannerShown(info({})), 'nothing on a Z9 with nothing advised');
assert(panelShown(info({ advised })) && bannerShown(info({ advised })), 'advised: panel and banner');
assert(bannerShown(info({ restart: { state: 'restarting' } })), 'banner while a restart runs (advice already cleared or not)');
assert(panelShown(info({ restart: { state: 'done' } })) && !bannerShown(info({ restart: { state: 'done' } })),
  'after a restart ended at rest: its outcome in the panel, no banner');
assert(panelShown(info({ restart: { state: 'error', error_code: 'auth_refused' } })), 'a failed restart is said');
assert(!bannerShown(info({ restart: { state: 'unconfirmed' } })) && bannerShown(info({ advised, restart: { state: 'unconfirmed' } })),
  'an unconfirmed restart keeps the banner only while the advice stays');

console.log('Test 2 — running, done');
assert(restartRunning(info({ restart: { state: 'sending' } })) && restartRunning(info({ restart: { state: 'restarting' } })), 'sending, restarting: running');
for (const s of ['done', 'unconfirmed', 'error']) assert(!restartRunning(info({ restart: { state: s } })), `${s}: not running`);
assert(panelDone(info({ restart: { state: 'done' } })), 'done once the advice is cleared');
assert(!panelDone(info({ advised, restart: { state: 'done' } })), 'advised again after a restart: not done');

console.log('Test 3 — the lines');
assert(restartLine(null) === null && restartLine({ state: 'odd' }) === null, 'no line without a known state');
assert(restartLine({ state: 'restarting' }).key === 'z9_restart.state.restarting', 'state line');
const e = restartLine({ state: 'error', error_code: 'auth_refused', message: 'x' });
assert(e.key === 'z9_restart.state.error_auth_refused', 'error line by code');
const u = restartLine({ state: 'error', error_code: 'other', message: 'HTTP 500' });
assert(u.key === 'z9_restart.state.error_refused' && u.values.message === 'HTTP 500', 'an unknown error code reads as refused, with its message');
assert(refusalKey({ code: 'not_at_rest' }) === 'z9_restart.refusal.not_at_rest', 'own refusal');
assert(refusalKey({ code: 'sol_session_in_progress' }) === 'errors.sol_session_in_progress', 'freeglaz busy: the shared error');
assert(refusalKey({ code: null, message: 'boom' }) === null, 'no code: the message itself');

console.log('Test 4 — only a restart followed here is said');
const old = info({ advised, restart: { id: 'r1', state: 'done' } });
const v = followedView(old, new Set());
assert(v.restart === null && v.advised === advised, 'a past restart is not said next to a new advice');
assert(panelShown(v) && !panelDone(v) && restartLine(v.restart) === null, 'the panel shows the advice alone');
assert(followedView(old, new Set(['r1'])).restart?.id === 'r1', 'a restart followed here keeps its outcome');
const running = info({ restart: { id: 'r2', state: 'restarting' } });
assert(followedView(running, new Set()) === running, 'a running restart is always said');
assert(!panelShown(followedView(info({ restart: { id: 'r1', state: 'done' } }), new Set())), 'cleared, not followed here: nothing');
assert(followedView(null, new Set()) === null && followedView(info({}), new Set()).restart === null, 'no answer, no restart');

console.log(`\n${pass} passed, ${fail} failed`);
if (fail) process.exit(1);
