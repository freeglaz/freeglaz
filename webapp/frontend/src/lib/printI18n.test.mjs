/**
 * Print interface in French and English (note 198, P5): one vocabulary for both print
 * paths, no English left in the French interface, the same keys in both languages.
 *
 * Run: node webapp/frontend/src/lib/printI18n.test.mjs
 */
import { readFileSync } from 'node:fs';
import { fileURLToPath } from 'node:url';
import { dirname, join } from 'node:path';
import { queueShortcut, isMac } from './platform.js';

const here = dirname(fileURLToPath(import.meta.url));
const src = join(here, '..');
const read = (p) => readFileSync(p, 'utf-8');
let pass = 0, fail = 0;
function assert(cond, msg) { if (cond) { pass++; console.log(`  ✓ ${msg}`); } else { fail++; console.error(`  ✗ ${msg}`); } }
const fr = JSON.parse(read(join(src, 'i18n/locales/fr.json')));
const en = JSON.parse(read(join(src, 'i18n/locales/en.json')));

// 1. Same keys; identical strings only where both languages say the same (HP terms, units).
const SAME = new Set(['print.advanced_max_detail', 'print.gloss_enhancer_label', 'print.copies_label',
  'print.advanced_position_x', 'print.advanced_position_y', 'print.advanced_orientation',
  'print.advanced_orientation_auto', 'print.advanced_dry_time_normal', 'print.sidebar_app_title',
  'print.paper_card_gloss_enhancer', 'print.paper_card_max_detail', 'print.icc_tooltip_mismatch_reason',
  'print.details_qualification', 'print.details_file_converted', 'queue.modal_remove_unnamed',
  'queue.pages_one', 'queue.pages_other', 'queue.technical_mode',
  'preview_msg.unknown_other']);
for (const ns of ['print', 'queue', 'preview_msg']) {
  const a = Object.keys(fr[ns]).sort().join(), b = Object.keys(en[ns]).sort().join();
  assert(a === b, `${ns}: same keys in fr and en`);
  const same = Object.keys(fr[ns]).filter((k) => typeof fr[ns][k] === 'string' && fr[ns][k] === en[ns][k] && !SAME.has(`${ns}.${k}`));
  assert(same.length === 0, `${ns}: nothing left untranslated${same.length ? ': ' + same.join(', ') : ''}`);
}

// 2. Labels that were English in the French interface.
assert(fr.print.advanced_dry_time === 'Temps de séchage' && fr.print.advanced_render_mode === 'Mode de rendu', 'dry time, render mode');
assert(/^Rouleau/.test(fr.print.paper_card_roll) && /^Feuille/.test(fr.print.paper_card_sheet), 'roll, sheet');
assert(fr.print.preview_dpi_unit === 'ppp' && en.print.preview_dpi_unit === 'ppi', 'resolution unit: ppp / ppi');
assert(!/\bjobs?\b/i.test(JSON.stringify(fr.queue)), 'queue: « travaux », not « jobs »');
assert(!/Auto-refresh/.test(fr.queue.footer_autorefresh), 'queue: refresh translated');

// 3. One vocabulary: qualities Best / Normal / Fast (values unchanged), HP terms uniform.
assert(['Optimale', 'Normale', 'Rapide'].join() === ['HIGH', 'NORMAL', 'FAST'].map((q) => fr.print[`quality_${q}`]).join(), 'qualities in French');
assert(['Best', 'Normal', 'Fast'].join() === ['HIGH', 'NORMAL', 'FAST'].map((q) => en.print[`quality_${q}`]).join(), 'qualities in English');
const params = read(join(src, 'components/Sidebar/ParamsSection.jsx'));
assert(/label: t\(`print\.quality_\$\{o\}`\)/.test(params) && /label: t\(`print\.quality_\$\{o\.value\}`\)/.test(params), 'quality labels translated, values kept');
const walk = (o, p = '') => Object.entries(o).flatMap(([k, v]) => (typeof v === 'object' ? walk(v, `${p}${k}.`) : [[`${p}${k}`, v]]));
for (const [lang, loc] of [['fr', fr], ['en', en]]) {
  const odd = walk(loc).filter(([, v]) => /MaxDetail|Gloss enhancer|Détail maximal/.test(v)).map(([k]) => k);
  assert(odd.length === 0, `${lang}: Gloss Enhancer and Max Detail spelt one way${odd.length ? ': ' + odd.join(', ') : ''}`);
}
assert(typeof fr.print.max_detail_help === 'string' && typeof en.print.max_detail_help === 'string', 'Max Detail has its help');
assert(/help=\{t\('print\.max_detail_help'\)\}/.test(read(join(src, 'components/Sidebar/AdvancedSection.jsx'))), 'help shown by the switch');

// 4. Platform shortcut and decimal separator.
assert(queueShortcut({ platform: 'MacIntel' }) === '⌘J' && queueShortcut({ platform: 'Linux x86_64' }) === 'Ctrl+J', 'shortcut per platform');
assert(isMac({ userAgentData: { platform: 'macOS' } }) && !isMac({ userAgent: 'X11; Linux' }), 'macOS detected');
assert(/queueShortcut\(\)/.test(read(join(src, 'components/JobQueue/JobQueuePanel.jsx'))), 'queue footer uses the platform shortcut');
assert(/Intl\.NumberFormat\(i18n\.language/.test(read(join(src, 'lib/format.js'))), 'paper widths with the language decimal separator');

console.log(`\n${pass} passed, ${fail} failed`);
if (fail) process.exit(1);
