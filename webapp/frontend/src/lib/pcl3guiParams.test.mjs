/**
 * PCL3GUI print parameters: Max Detail is sent as the user set it, on both paths.
 *
 * Run: node webapp/frontend/src/lib/pcl3guiParams.test.mjs
 */
import { readFileSync } from 'node:fs';
import { fileURLToPath } from 'node:url';
import { dirname, join } from 'node:path';
import { backendMaxDetail } from './pcl3guiParams.js';

const here = dirname(fileURLToPath(import.meta.url));
const src = join(here, '..');
const read = (p) => readFileSync(p, 'utf-8');

let pass = 0, fail = 0;
function assert(cond, msg) { if (cond) { pass++; console.log(`  ✓ ${msg}`); } else { fail++; console.error(`  ✗ ${msg}`); } }

// 1. Max Detail: the switch as it is, on both paths.
for (const pdl of ['PDF', 'PCL3GUI']) {
  assert(backendMaxDetail({ pdl, maxDetail: true }) === 'ON', `${pdl}: switch on -> ON`);
  assert(backendMaxDetail({ pdl, maxDetail: false }) === 'OFF', `${pdl}: switch off -> OFF`);
}
assert(backendMaxDetail(undefined) === 'OFF', 'no state -> OFF');

// 2. On by default, and no longer forced off or disabled on the PCL3GUI path.
const app = read(join(src, 'App.jsx'));
assert(/maxDetail: true,/.test(app), 'default: Max Detail on');
assert(app.includes('max_detail:     backendMaxDetail(advanced)'), 'App sends backendMaxDetail(advanced)');
const adv = read(join(src, 'components/Sidebar/AdvancedSection.jsx'));
assert(!/disabled=\{value\.pdl === 'PCL3GUI'\}/.test(adv), 'switch not disabled on PCL3GUI');

console.log(`\n${pass} passed, ${fail} failed`);
if (fail) process.exit(1);
