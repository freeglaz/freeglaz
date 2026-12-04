/**
 * Progress of a print job (note 198, P6): the step, and a percentage only when measured.
 *
 * Run: node webapp/frontend/src/lib/printProgress.test.mjs
 */
import { readFileSync } from 'node:fs';
import { fileURLToPath } from 'node:url';
import { dirname, join } from 'node:path';
import { STEPS, stepOf, measuredFraction, stepKey, phaseOf, formatElapsed } from './printProgress.js';

const here = dirname(fileURLToPath(import.meta.url));
const src = join(here, '..');
const repo = join(src, '..', '..', '..');
const read = (p) => readFileSync(p, 'utf-8');
let pass = 0, fail = 0;
function assert(cond, msg) { if (cond) { pass++; console.log(`  ✓ ${msg}`); } else { fail++; console.error(`  ✗ ${msg}`); } }
const fr = JSON.parse(read(join(src, 'i18n/locales/fr.json'))).print;
const en = JSON.parse(read(join(src, 'i18n/locales/en.json'))).print;

// 1. The steps are the worker's (print_worker._LIB_STAGE_MAP + the initial event).
const worker = read(join(repo, 'webapp/backend/services/print_worker.py'));
const map = worker.slice(worker.indexOf('_LIB_STAGE_MAP'), worker.indexOf('_LIB_STAGE_SPAN'));
const libSteps = [...map.matchAll(/^\s+"([a-z_]+)":\s+\(JobStage/gm)].map((m) => m[1]).filter((s) => s !== 'done');
assert(libSteps.length === 8 && libSteps.every((s) => STEPS.includes(s)), `every worker step known (${libSteps.join(',')})`);
assert(/data=\{"step": "init"\}/.test(worker), 'the initial event is the "init" step');
for (const s of STEPS) assert(typeof fr[`step_${s}`] === 'string' && typeof en[`step_${s}`] === 'string', `step ${s}: fr and en`);
assert(stepKey('raster') === 'print.step_raster' && stepKey(null) === 'print.step_init' && stepKey('bogus') === 'print.step_init', 'step keys');
assert(phaseOf('sending') === 'transmission' && phaseOf('prn') === 'preparation', 'preparation, then transmission');

// 2. Measured only with done and total.
const ev = (data) => ({ data });
assert(stepOf(ev({ step: 'pdf' })) === 'pdf' && stepOf(ev({})) === null && stepOf(null) === null, 'stepOf');
for (const s of ['validate', 'pdf', 'preflight', 'prn', 'send']) {
  assert(measuredFraction(ev({ step: s })) === null, `PDF path, ${s}: nothing measured, no percentage`);
}
assert(measuredFraction(ev({ step: 'raster', done: 50, total: 200 })) === 0.25, 'raster rows: measured');
assert(measuredFraction(ev({ step: 'sending', done: 5, total: 4 })) === 1, 'clamped to 1');
assert(measuredFraction(ev({ step: 'sending', done: 1, total: 0 })) === null, 'no total: nothing measured');
assert(formatElapsed(0) === '0:00' && formatElapsed(65.9) === '1:05', 'elapsed m:ss');

// 3. The button and the status bar never show the worker's fixed milestones as a percentage.
const button = read(join(src, 'components/Sidebar/PrintButton.jsx'));
assert(!/progress \* 100|pctNum/.test(button), 'button: no percentage from the fixed milestones');
assert(/fraction != null \? fmtPct\(fraction \* 100\) : formatElapsed\(elapsed\)/.test(button), 'button: measured percentage, else elapsed time');
assert(/animate-pulse/.test(button) && !/bg-accent\/\d/.test(button), 'button: an activity bar when nothing is measured');
assert(/t\(stepKey\(printJob\?\.step\)\)/.test(button), 'button: the step named');
const bar = read(join(src, 'components/StatusBar/StatusBar.jsx'));
assert(!/progress \* 100/.test(bar) && /printJob\?\.fraction != null/.test(bar), 'status bar: the same rule');
assert(!('sending_to_z9' in fr), 'the one label "Sending to Z9" for every step is gone');

console.log(`\n${pass} passed, ${fail} failed`);
if (fail) process.exit(1);
