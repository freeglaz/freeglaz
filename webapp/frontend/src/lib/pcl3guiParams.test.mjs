/**
 * PCL3GUI print parameters: Max Detail is sent as the user set it, on both paths.
 *
 * Run: node webapp/frontend/src/lib/pcl3guiParams.test.mjs
 */
import { readFileSync } from 'node:fs';
import { fileURLToPath } from 'node:url';
import { dirname, join } from 'node:path';
import {
  backendMaxDetail, pcl3guiStatus, sourcePpiText, formatBytes, formatDuration, formatMegapixels,
} from './pcl3guiParams.js';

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

// 3. Panel facts (C5).
assert(pcl3guiStatus(null) === 'pending' && pcl3guiStatus({ status: 'bogus' }) === 'pending', 'no preview: pending');
for (const st of ['qualified', 'not_qualified', 'incompatible']) assert(pcl3guiStatus({ status: st }) === st, `status ${st}`);
assert(sourcePpiText({ source_ppi: [300, 300] }, 'en') === '300', 'one value when the axes agree');
assert(sourcePpiText({ source_ppi: [299.9994, 299.9994] }, 'fr') === '300', '118.11 px/cm shown as 300');
assert(sourcePpiText({ source_ppi: [300, 600] }, 'en') === '300 × 600', 'both values otherwise');
assert(sourcePpiText({ source_ppi: [0, 0] }, 'en') === null, 'invalid: nothing');
assert(formatBytes(102_000_000, 'en') === '102 MB', `MB in English (${formatBytes(102_000_000, 'en')})`);
assert(/^102\s?Mo$/.test(formatBytes(102_000_000, 'fr')), `Mo in French (${formatBytes(102_000_000, 'fr')})`);
assert(/^2[.,]6\s?G/.test(formatBytes(2_590_000_000, 'en')), `GB (${formatBytes(2_590_000_000, 'en')})`);
assert(/^1[.,]7\s?T/.test(formatBytes(1.7e12, 'fr')), `TB (${formatBytes(1.7e12, 'fr')})`);
assert(formatDuration(8.3, 'en') === '8 sec', `seconds (${formatDuration(8.3, 'en')})`);
assert(formatDuration(0.2, 'en') === '1 sec', 'never 0 s');
assert(formatDuration(204, 'en') === '3 min', `minutes above 2 min (${formatDuration(204, 'en')})`);
assert(formatMegapixels(33_930_000, 'en') === '33.9' && formatMegapixels(837_000_000, 'fr') === '837', 'megapixels');

// 4. Every key the panel uses exists in both languages, and the PCL3GUI panel is mounted
//    only for the PCL3GUI path.
const fr = JSON.parse(read(join(src, 'i18n/locales/fr.json'))).print;
const en = JSON.parse(read(join(src, 'i18n/locales/en.json'))).print;
const panel = read(join(src, 'components/Sidebar/Pcl3guiPanel.jsx'));
const keys = new Set([...panel.matchAll(/t\('print\.(pcl3gui_[a-z_]+)'/g)].map((m) => m[1]));
for (const st of ['qualified', 'not_qualified', 'incompatible', 'pending']) keys.add(`pcl3gui_status_${st}`);
for (const u of ['inch', 'cm', 'none']) keys.add(`pcl3gui_d_file_value_${u}`);
for (const d of ['unidir', 'bidir']) keys.add(`pcl3gui_direction_${d}`);
assert(keys.size > 30, `panel keys found (${keys.size})`);
const missing = [...keys].filter((k) => !(k in fr) || !(k in en));
assert(missing.length === 0, `all panel keys in fr and en${missing.length ? ': missing ' + missing.join(', ') : ''}`);
const extra = Object.keys(fr).filter((k) => k.startsWith('pcl3gui_') && !(k in en));
assert(extra.length === 0, 'same pcl3gui keys in fr and en');
const sidebar = read(join(src, 'components/Sidebar/Sidebar.jsx'));
assert(/advanced\?\.pdl === 'PCL3GUI' && \(\s*<Pcl3guiPanel/.test(sidebar), 'panel only on the PCL3GUI path');
assert(read(join(src, 'api/client.js')).includes('pcl3gui:           raw.pcl3gui || null'), 'preview carries pcl3gui');
assert(!/<Select[^>]*ppi/i.test(panel) && !/resolution_select/.test(panel), 'no resolution selector');
assert(fr.pcl3gui_d_prn_value.includes('borne supérieure') && en.pcl3gui_d_prn_value.includes('upper bound'),
  'the PRN size is labelled as an upper bound');

console.log(`\n${pass} passed, ${fail} failed`);
if (fail) process.exit(1);
