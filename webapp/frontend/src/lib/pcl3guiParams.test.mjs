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
  qualityOptions, comboDeclared, extraPassesShown, backendExtraPasses, PCL3GUI_QUALITIES,
  reserveItems,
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
assert(sourcePpiText({ source_ppi: [1200, 1200] }, 'fr') === '1200', 'no thousands separator');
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
assert(sidebar.indexOf('<Pcl3guiPanel') < sidebar.indexOf('<AdvancedSection'), 'panel right after the print settings');
assert(read(join(src, 'api/client.js')).includes('pcl3gui:           raw.pcl3gui || null'), 'preview carries pcl3gui');
assert(!/<Select[^>]*ppi/i.test(panel) && !/resolution_select/.test(panel), 'no resolution selector');
assert(fr.pcl3gui_d_prn_value.includes('borne supérieure') && en.pcl3gui_d_prn_value.includes('upper bound'),
  'the PRN size is labelled as an upper bound');

// 5. Qualities and extra passes on the PCL3GUI path (C7). Choices as the backend sends
//    them for Canson Photolustre RC (test_printer_modes.py).
const photolustre = { printer_modes: { read: true, choices: [
  { quality: 'HIGH', max_detail: 'OFF', extra_passes: 'OFF' },
  { quality: 'HIGH', max_detail: 'OFF', extra_passes: 'ON' },
  { quality: 'HIGH', max_detail: 'ON', extra_passes: 'OFF' },
  { quality: 'FAST', max_detail: 'OFF', extra_passes: 'OFF' },
] } };
const unread = { printer_modes: { read: false, choices: [] } };
const vals = (opts) => opts.map((o) => (typeof o === 'string' ? o : `${o.value}${o.disabled ? '-' : ''}`)).join(',');
assert(vals(qualityOptions('PDF', photolustre, 'NORMAL')) === 'HIGH,NORMAL,FAST', 'PDF: the three values, unchanged');
assert(vals(qualityOptions('PCL3GUI', photolustre, 'HIGH')) === 'HIGH,FAST', 'PCL3GUI: HIGH and FAST declared');
assert(vals(qualityOptions('PCL3GUI', photolustre, 'NORMAL')) === 'HIGH,NORMAL-,FAST',
  'an undeclared current choice stays shown, disabled');
assert(vals(qualityOptions('PCL3GUI', unread, 'HIGH')) === 'HIGH,FAST-', 'modes not read: only the qualified quality');
assert(qualityOptions('PCL3GUI', unread, 'FAST').find((o) => o.value === 'FAST').reason === 'modes_not_read', 'reason given');
assert(!PCL3GUI_QUALITIES.includes('AUTOSELECT'), 'AUTOSELECT not offered');
assert(comboDeclared(photolustre, 'HIGH', 'ON', 'OFF') === true, 'BEST + Max Detail declared');
assert(comboDeclared(photolustre, 'FAST', 'ON', 'OFF') === false, 'FAST + Max Detail not declared');
assert(comboDeclared(unread, 'HIGH', 'ON') === null, 'unknown when not read');
assert(extraPassesShown({ pdl: 'PCL3GUI', maxDetail: false }, photolustre, 'HIGH') === true, 'extra passes offered with HIGH, Max Detail off');
assert(extraPassesShown({ pdl: 'PCL3GUI', maxDetail: true }, photolustre, 'HIGH') === false, 'not with Max Detail on (Photolustre)');
assert(extraPassesShown({ pdl: 'PCL3GUI', maxDetail: true, extraPasses: true }, photolustre, 'HIGH') === true, 'never hidden while on');
assert(extraPassesShown({ pdl: 'PDF', maxDetail: false }, photolustre, 'HIGH') === false, 'never on the PDF path');
assert(backendExtraPasses({ pdl: 'PCL3GUI', extraPasses: true }) === 'ON', 'PCL3GUI: ON sent');
assert(backendExtraPasses({ pdl: 'PDF', extraPasses: true }) === 'OFF', 'PDF: never sent');
assert(read(join(src, 'App.jsx')).includes('extra_passes:   backendExtraPasses(advanced)'), 'App sends extra_passes');
for (const k of ['quality_not_declared', 'quality_modes_not_read', 'pcl3gui_undeclared_hint', 'advanced_extra_passes']) {
  assert(k in fr && k in en, `label ${k} in fr and en`);
}

// 6. Recorded mode (C8): labels in both languages, shown in the job popover.
const frq = JSON.parse(read(join(src, 'i18n/locales/fr.json'))).queue;
const enq = JSON.parse(read(join(src, 'i18n/locales/en.json'))).queue;
for (const k of ['recorded_mode', 'recorded_mode_hint', 'reported_paper', 'requested_page', 'reported_paper_hint']) assert(k in frq && k in enq, `queue.${k} in fr and en`);
assert(read(join(src, 'components/JobQueue/JobPreviewPopover.jsx')).includes('job.recorded_mode &&'),
  'popover shows the recorded mode only when known');
assert(read(join(src, 'components/JobQueue/JobPreviewPopover.jsx')).includes('job.recorded_mode?.media_size_mm &&'),
  'popover shows the reported paper only when known');
assert(/Ni l'une ni l'autre n'est une mesure physique/.test(frq.reported_paper_hint), 'reported, not measured (fr)');

// 7. Reach of the qualification (lot 186): reserves of the one notice, localised, in both
// languages; unknown codes dropped; the panel names the run's paper source.
{
  const info = { reserves: [
    { code: 'size', printed_width_px: 4488, printed_rows: 6141, width_px: 14173, rows: 70866 },
    { code: 'rows', wider: true, width_px: 14173, row_bytes_estimate: 43937, widest_printed_px: 8976, longest_row_received: 20192 },
    { code: 'page_length', page_length_mm: 15500 },
    { code: 'unknown' },
  ] };
  const items = reserveItems(info, 'en');
  assert(items.map((i) => i.code).join() === 'size,rows,page_length', 'reserves kept in order, unknown dropped');
  assert(reserveItems({ reserves: [{ code: 'roll' }] }, 'fr').length === 0, 'no roll reserve since the roll prints of 2/12');
  const merged = reserveItems({ reserves: [{ code: 'size', printed_width_px: 13819, printed_rows: 402,
    printed_rasters: [[5669, 3784], [13819, 402]], width_px: 13819, rows: 3784 }] }, 'en');
  assert(merged[0].params.printed === '5,669 × 3,784 px, 13,819 × 402 px', 'size: every printed raster, each on its own');
  assert(items[0].params.printed === '4,488 × 6,141 px', 'size: one run without the list keeps its own raster');
  assert(items[0].params.w === '14,173' && items[0].params.pw === '4,488', 'pixel counts localised (en)');
  assert(items[1].params.longest === '20,192', 'longest row received shown');
  assert(items[1].key === 'print.pcl3gui_reserve_rows_wider', 'wider than any printed: its own wording');
  const narrow = reserveItems({ reserves: [{ code: 'rows', wider: false, width_px: 7000, row_bytes_estimate: 21700 }] }, 'en');
  assert(narrow[0].key === 'print.pcl3gui_reserve_rows', 'not wider: the estimated length only');
  assert(items[2].params.m === '15.5', 'page length in metres');
  assert(reserveItems(info, 'fr')[1].params.bytes.replace(/\s/g, '') === '43937', 'bytes localised (fr)');
  assert(reserveItems({}, 'fr').length === 0 && reserveItems(null, 'fr').length === 0, 'no reserves -> none');
  const frp = JSON.parse(read(join(src, 'i18n/locales/fr.json'))).print;
  const enp = JSON.parse(read(join(src, 'i18n/locales/en.json'))).print;
  assert(!('pcl3gui_reserve_roll' in frp) && !('pcl3gui_reserve_roll' in enp), 'roll reserve text gone (fr, en)');
  assert(frp.pcl3gui_reserve_size.includes('{{printed}}') && enp.pcl3gui_reserve_size.includes('{{printed}}'), 'size: the printed rasters listed');
  for (const k of ['pcl3gui_not_qualified_roll_hint', 'pcl3gui_reserve_size', 'pcl3gui_reserve_rows', 'pcl3gui_reserve_rows_wider', 'pcl3gui_reserve_page_length',
    'pcl3gui_d_size', 'pcl3gui_d_size_value', 'pcl3gui_source_MANUALFEED', 'pcl3gui_source_ROLL']) {
    assert(k in frp && k in enp, `print.${k} in fr and en`);
  }
  assert(!frp.pcl3gui_d_observed_value.includes('feuille manuelle')
    && frp.pcl3gui_d_observed_value.includes('{{source}}'), 'observed run: source from the run, not hard-coded');
  for (const k of ['pcl3gui_reserve_rows', 'pcl3gui_reserve_rows_wider']) {
    assert(/avant l'encodage/.test(frp[k]) && /mesurée à la construction du PRN/.test(frp[k]), `${k}: estimate, then measured (fr)`);
    assert(/before encoding/.test(enp[k]) && /measured when the PRN is built/.test(enp[k]), `${k}: estimate, then measured (en)`);
  }
  assert(!/plus larges/.test(frp.pcl3gui_reserve_rows) && !/wider/.test(enp.pcl3gui_reserve_rows), 'not wider: width not claimed');
  const panel = read(join(src, 'components/Sidebar/Pcl3guiPanel.jsx'));
  assert(panel.includes('reserveItems(info, lang)') && panel.includes('pcl3gui-reserves'), 'panel shows the reserves');
  assert(panel.includes('info?.qualified_on_sheet'), 'roll: the panel names the sheet print, not "never printed"');
}

console.log(`\n${pass} passed, ${fail} failed`);
if (fail) process.exit(1);
