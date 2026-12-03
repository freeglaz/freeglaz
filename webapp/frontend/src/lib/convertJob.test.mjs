/**
 * The conversion as a job in the interface (note 198, P7).
 *
 * Run: node webapp/frontend/src/lib/convertJob.test.mjs
 */
import { readFileSync } from 'node:fs';
import { fileURLToPath } from 'node:url';
import { dirname, join } from 'node:path';
import { CONVERT_STEPS, convertStepRows, convertErrorText, isRunning } from './convertJob.js';

const here = dirname(fileURLToPath(import.meta.url));
const src = join(here, '..');
const repo = join(src, '..', '..', '..');
const read = (p) => readFileSync(p, 'utf-8');
let pass = 0, fail = 0;
function assert(cond, msg) { if (cond) { pass++; console.log(`  ✓ ${msg}`); } else { fail++; console.error(`  ✗ ${msg}`); } }
const fr = JSON.parse(read(join(src, 'i18n/locales/fr.json')));
const en = JSON.parse(read(join(src, 'i18n/locales/en.json')));

// 1. The backend's steps and failure codes, each translated.
const jobs = read(join(repo, 'webapp/backend/services/convert_jobs.py'));
const route = read(join(repo, 'webapp/backend/routes/convert.py'));
const steps = jobs.match(/^STEPS = \(([^)]*)\)/m)[1].split(',').map((s) => s.trim().replace(/"/g, '')).filter(Boolean);
assert(JSON.stringify(steps) === JSON.stringify(CONVERT_STEPS), 'the same steps as the backend');
for (const s of CONVERT_STEPS) assert(fr.convert[`step_${s}`] && en.convert[`step_${s}`], `step ${s}: fr and en`);
const codes = new Set([...(jobs + route).matchAll(/ConvertFailure\(\s*"([a-z0-9_]+)"/g)].map((m) => m[1]));
for (const m of jobs.matchAll(/"([a-z]+_failed)"/g)) codes.add(m[1]);
codes.add('internal');
assert(codes.size >= 14, `failure codes found (${[...codes].join(', ')})`);
for (const c of codes) assert(fr.convert[`error_${c}`] && en.convert[`error_${c}`], `error ${c}: fr and en`);
for (const [k, v] of Object.entries(fr.convert)) {
  if (k.startsWith('error_')) assert(!/collink -|xlookup|Traceback/.test(v), `${k}: no raw tool output`);
}

// 2. Rows and texts.
const job = { status: 'running', steps: ['profiles', 'image_gamut', 'link_prepare', 'link_table', 'apply'], step: 'link_table', fraction: 0.4 };
assert(convertStepRows(job).map((r) => r.state).join() === 'done,done,done,current,pending', 'done, current, pending');
assert(convertStepRows({ ...job, status: 'done' }).every((r) => r.state === 'done'), 'all done at the end');
assert(isRunning(job) && isRunning({ status: 'cancelling' }) && !isRunning({ status: 'cancelled' }) && !isRunning(null), 'running until it has stopped');
const tFor = (loc) => (key, p = {}) => key.split('.').reduce((o, k) => o?.[k], loc)?.replace(/\{\{(\w+)\}\}/g, (_, k) => p[k] ?? '') ?? key;
const exFor = (loc) => (key) => typeof key.split('.').reduce((o, k) => o?.[k], loc) === 'string';
assert(convertErrorText(tFor(fr), exFor(fr), { code: 'collink_failed' }) === fr.convert.error_collink_failed, 'error by its code');
assert(convertErrorText(tFor(fr), exFor(fr), { code: 'brand_new' }) === fr.convert.error_generic, 'unknown code: generic sentence');
assert(convertErrorText(tFor(fr), exFor(fr), 'some string detail') === fr.convert.error_generic, 'a raw detail is never shown');

// 3. Static guarantees.
const page = read(join(src, 'components/Convert/ConvertPage.jsx'));
assert(/startJob\(/.test(page) && !/postConvert\(/.test(page), 'the page runs a job, not the blocking request');
assert(!/d\.message|e\.message/.test(page), 'no raw error message shown');
const prog = read(join(src, 'components/Convert/ConvertProgress.jsx'));
assert(/fraction != null && \(/.test(prog) && /animate-pulse/.test(prog), 'a percentage only when measured, else activity');
assert(/onCancel/.test(prog) && /convert\.cancelling/.test(prog), 'cancel, and "cancelling" until stopped');

console.log(`\n${pass} passed, ${fail} failed`);
if (fail) process.exit(1);
