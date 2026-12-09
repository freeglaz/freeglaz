/**
 * Print and measure (coupled measurement), interface consistency:
 *  1. fr / en parity of the `coupled` catalog, no empty string;
 *  2. every static `coupled.*` key used by the components exists in both;
 *  3. every code the interface translates mirrors the backend and is translated: refusals,
 *     warnings and their "not yet proven" items (coupled_page.preflight), outcomes and printer
 *     rest (services/coupled_measure, printer_rest), the route's own refusals, the steps;
 *  4. static guarantees: a chart printed for a coupled measurement is never offered a scan on
 *     its own (wizard, Measurements), and leaving the wizard never ends a running session.
 *
 * Run: node webapp/frontend/src/lib/coupledMeasure.i18n.test.mjs
 */
import { readFileSync } from 'node:fs';
import { fileURLToPath } from 'node:url';
import { dirname, join } from 'node:path';
import { REFUSAL_CODES, RESULTS, ROUTE_CODES, STEPS, UNPROVEN_ITEMS, WARNING_CODES } from './coupledMeasure.js';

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

console.log('Test 1 — fr / en parity of the coupled catalog');
const kf = flat(fr.coupled).sort(), ke = flat(en.coupled).sort();
assert(JSON.stringify(kf) === JSON.stringify(ke), `same ${kf.length} keys in fr and en`);
assert(kf.every((k) => String(get(fr.coupled, k)).trim() && String(get(en.coupled, k)).trim()), 'no empty string');
for (const k of kf) {
  const vars = (s) => sorted([...String(s).matchAll(/\{\{(\w+)\}\}/g)].map((m) => m[1]));
  assert(vars(get(fr.coupled, k)) === vars(get(en.coupled, k)), `same placeholders: coupled.${k}`);
}

console.log('Test 2 — static keys used by the components');
const files = ['components/Charts/CoupledMeasure.jsx', 'components/Charts/ArgyllProfileWizard.jsx',
  'components/Mesures/MesuresPage.jsx', 'lib/coupledMeasure.js'];
const used = new Set();
for (const f of files) for (const m of read(join(src, f)).matchAll(/t\('(coupled\.[a-z0-9_.]+)'/g)) used.add(m[1]);
assert(used.size >= 20, `${used.size} static keys found`);
for (const k of used) assert(both(k), k);

console.log('Test 3 — codes mirrored from the backend, each translated');
const page = read(join(repo, 'lib/z9_client/coupled_page.py'));
const pre = page.slice(page.indexOf('def preflight('));
const refusals = [...pre.matchAll(/refuse\("([a-z0-9_]+)"/g)].map((m) => m[1]);
const warnings = [...pre.matchAll(/warn\("([a-z0-9_]+)"/g)].map((m) => m[1]);
const items = [...pre.matchAll(/unproven\.append\(\("([a-z0-9_]+)"/g)].map((m) => m[1]);
assert(sorted(new Set(refusals)) === sorted(REFUSAL_CODES), `refusals mirror the backend (${refusals})`);
assert(sorted(new Set(warnings)) === sorted(WARNING_CODES), `warnings mirror the backend (${warnings})`);
assert(sorted(items) === sorted(UNPROVEN_ITEMS), `"not yet proven" items mirror the backend (${items})`);
for (const c of REFUSAL_CODES) assert(both(`coupled.refusal.${c}`), `refusal.${c}`);
for (const c of WARNING_CODES) assert(both(`coupled.warning.${c}`), `warning.${c}`);
for (const c of UNPROVEN_ITEMS) assert(both(`coupled.unproven.${c}`), `unproven.${c}`);
const svc = read(join(repo, 'webapp/backend/services/coupled_measure.py'));
const results = new Set([...svc.matchAll(/"(not_sent|print_failed|measure_failed|indeterminate|measured)"/g)].map((m) => m[1]));
assert(sorted(results) === sorted(RESULTS), `outcomes mirror the service (${[...results]})`);
for (const r of RESULTS) assert(both(`coupled.result.${r}_title`) && both(`coupled.result.${r}`), `result.${r}`);
const rest = read(join(repo, 'lib/z9_client/printer_rest.py'));
for (const r of ['silent', 'error', 'timeout']) {
  assert(rest.includes(`"${r}"`) && both(`coupled.result.rest_${r}`), `printer rest "${r}" translated`);
}
const routes = read(join(repo, 'webapp/backend/routes/charts.py')) + read(join(repo, 'webapp/backend/services/printer_activity.py'));
for (const c of ROUTE_CODES) assert(routes.includes(`"${c}"`), `route code ${c} sent by the backend`);
for (const c of ['sol_session_in_progress', 'print_in_progress', 'calibration_in_progress', 'restart_in_progress',
  'chart_printed_coupled']) assert(both(`errors.${c}`), `errors.${c}`);
for (const s of STEPS) assert(both(`coupled.step.${s}`), `step.${s}`);
assert(both('coupled.step.before_measure_stab'), 'step with stabilisation');

console.log('Test 4 — a chart printed coupled is never offered a scan on its own');
const wiz = read(join(src, 'components/Charts/ArgyllProfileWizard.jsx'));
assert((wiz.match(/onClick=\{doScan\}/g) || []).length === 1
  && /phase === 'scanready' && selected && !selectedExternal && !selectedCoupled && !scanUnsupported && \(\s*<div className="px-6/.test(wiz),
  'wizard: the scan button only for a chart not printed coupled, where the scan alone is offered');
assert(/scanUnsupported \? \(\s*\/\/[^\n]*\n\s*<div[^>]*\n[^>]*data-testid="scan-unsupported-model"/.test(wiz),
  'wizard: where the scan alone is unavailable, only why (no instructions, no cooldown)');
assert(/!isValidate && !selectedExternal && !selectedCoupled && \(/.test(wiz), 'wizard: no "scan again" after a coupled measurement');
assert(/phase !== 'scanning' && phase !== 'measuring'/.test(wiz), 'wizard: leaving never ends a running session');
assert(/setScanInfo\(\{ ti3: job\.ti3[^}]*\}\);\s*setPhase\('scanned'\)/.test(wiz), 'wizard: a measured session goes on to the profile');
const mes = read(join(src, 'components/Mesures/MesuresPage.jsx'));
assert(/printedCoupled\(id\) \? \(/.test(mes) && mes.indexOf('printedCoupled(id)') < mes.indexOf('onClick={openScan}'),
  'Measurements: the note instead of the scan flow for a chart printed coupled');

console.log('Test 5 — Z9 Pro and cutter wording');
assert(get(fr, 'chart_create.z9pro_pcl3gui_not_printed') === undefined && get(en, 'chart_create.z9pro_pcl3gui_not_printed') === undefined
  && !wiz.includes('z9pro_pcl3gui_not_printed'), 'the refuted "PCL3GUI on a Z9 Pro" warning is gone');
for (const k of ['settings.printers.partial_warning_z9pro', 'measurement.note.z9pro']) {
  assert(/Imprimer et mesurer/.test(get(fr, k)) && /premier rouleau/.test(get(fr, k)) && /Print and measure/.test(get(en, k))
    && /first roll/.test(get(en, k)), `${k}: printed and measured together, on the first roll`);
  assert(/mesure seule/.test(get(fr, k)) && /already printed is not available/.test(get(en, k)), `${k}: measuring alone not available`);
}
assert(get(fr, 'modify_mechanical.cutter_label') === 'Couteau horizontal', '"Couteau horizontal"');
assert(!JSON.stringify(fr).includes('écoupeur'), 'no "découpeur" left');
assert(both('chart_create.cutter_off_roll') && /result\?\.media_source === 'roll' \? '\\n\\n' \+ t\('chart_create\.cutter_off_roll'\)/.test(wiz),
  'the plain print of a roll chart asks to leave the cutter off');
assert(/couteau horizontal est activé/.test(get(fr, 'coupled.warning.cutter_enabled')), 'the coupled check asks the same');

console.log(`\n${pass} passed, ${fail} failed`);
if (fail) process.exit(1);
