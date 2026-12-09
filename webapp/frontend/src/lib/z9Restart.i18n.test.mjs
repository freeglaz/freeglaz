/**
 * Z9 restart advised after a SOL print, interface consistency:
 *  1. fr / en parity of the `z9_restart` catalogue, same placeholders, no empty string;
 *  2. every static `z9_restart.*` key used by the components exists in both;
 *  3. the states, failures and refusals mirror the server (services/z9_restart) and are
 *     translated; the busy refusals fall back on the shared errors;
 *  4. where it shows: the banner in the Print tab and in the chart printing, the panel in a
 *     coupled session's outcome; the cut reminder after any coupled print.
 *
 * Run: node webapp/frontend/src/lib/z9Restart.i18n.test.mjs
 */
import { readFileSync } from 'node:fs';
import { fileURLToPath } from 'node:url';
import { dirname, join } from 'node:path';
import { RESTART_ERRORS, RESTART_REFUSALS, RESTART_STATES } from './z9Restart.js';

const here = dirname(fileURLToPath(import.meta.url));
const src = join(here, '..');
const repo = join(src, '..', '..', '..');
const read = (p) => readFileSync(p, 'utf-8');
const fr = JSON.parse(read(join(src, 'i18n/locales/fr.json')));
const en = JSON.parse(read(join(src, 'i18n/locales/en.json')));

let pass = 0, fail = 0;
function assert(cond, msg) { if (cond) { pass++; console.log(`  ✓ ${msg}`); } else { fail++; console.error(`  ✗ ${msg}`); } }
const flat = (o, p = '') => Object.entries(o).flatMap(([k, v]) => (v && typeof v === 'object' ? flat(v, `${p}${k}.`) : [`${p}${k}`]));
const get = (cat, key) => key.split('.').reduce((o, k) => (o == null ? undefined : o[k]), cat);
const both = (key) => get(fr, key) !== undefined && get(en, key) !== undefined;
const sorted = (a) => [...a].sort().join();

console.log('Test 1 — fr / en parity of the z9_restart catalogue');
const kf = flat(fr.z9_restart).sort(), ke = flat(en.z9_restart).sort();
assert(JSON.stringify(kf) === JSON.stringify(ke), `same ${kf.length} keys in fr and en`);
assert(kf.every((k) => String(get(fr.z9_restart, k)).trim() && String(get(en.z9_restart, k)).trim()), 'no empty string');
const vars = (s) => sorted([...String(s).matchAll(/\{\{(\w+)\}\}/g)].map((m) => m[1]));
for (const k of kf) assert(vars(get(fr.z9_restart, k)) === vars(get(en.z9_restart, k)), `same placeholders: z9_restart.${k}`);

console.log('Test 2 — static keys used by the components');
const comp = read(join(src, 'components/Z9Restart/Z9Restart.jsx'));
const used = new Set([...comp.matchAll(/t\('(z9_restart\.[a-z0-9_.]+)'/g)].map((m) => m[1]));
assert(used.size >= 10, `${used.size} static keys found`);
for (const k of used) assert(both(k), k);
assert(both('common.close'), 'common.close');

console.log('Test 3 — states, failures and refusals mirror the server');
const svc = read(join(repo, 'webapp/backend/services/z9_restart.py'));
const states = new Set([...svc.matchAll(/state="([a-z0-9_]+)"/g), ...svc.matchAll(/"state": "([a-z0-9_]+)"/g)].map((m) => m[1]));
const errors = new Set([...svc.matchAll(/error_code="([a-z0-9_]+)"/g)].map((m) => m[1]));
const refusals = new Set([...svc.matchAll(/RestartRefused\("([a-z0-9_]+)"/g)].map((m) => m[1]));
assert(sorted(states) === sorted(RESTART_STATES), `states mirror the server (${[...states]})`);
assert(sorted(errors) === sorted(RESTART_ERRORS), `failures mirror the server (${[...errors]})`);
assert(sorted(refusals) === sorted(RESTART_REFUSALS), `refusals mirror the server (${[...refusals]})`);
for (const s of RESTART_STATES.filter((x) => x !== 'error')) assert(both(`z9_restart.state.${s}`), `state.${s}`);
for (const e of RESTART_ERRORS) assert(both(`z9_restart.state.error_${e}`), `state.error_${e}`);
for (const r of RESTART_REFUSALS) assert(both(`z9_restart.refusal.${r}`), `refusal.${r}`);
for (const c of ['sol_session_in_progress', 'print_in_progress', 'calibration_in_progress', 'restart_in_progress']) {
  assert(both(`errors.${c}`), `busy refusal errors.${c}`);
}

console.log('Test 4 — where it shows');
const side = read(join(src, 'components/Sidebar/Sidebar.jsx'));
const wiz = read(join(src, 'components/Charts/ArgyllProfileWizard.jsx'));
const cm = read(join(src, 'components/Charts/CoupledMeasure.jsx'));
assert(/<Z9RestartBanner\b/.test(side), 'banner in the Print tab');
assert(/phase === 'preview' && [^\n]*<Z9RestartBanner\b/.test(wiz), 'banner in the chart printing');
assert(/<Z9RestartPanel\s*\/>/.test(cm), 'panel in a coupled session\'s outcome');
assert(/if \(o\.printed\) lines\.push\(t\('coupled\.result\.cut_note'\)\)/.test(cm) && both('coupled.result.cut_note'),
  'cut reminder after any coupled print');
assert(get(fr, 'coupled.result.restart_advised') === undefined && get(en, 'coupled.result.restart_advised') === undefined,
  'the outcome leaves the restart to the panel');
assert(!/disabled=\{[^}]*advised/.test(side + wiz), 'nothing is disabled by the advice');

console.log(`\n${pass} passed, ${fail} failed`);
if (fail) process.exit(1);
