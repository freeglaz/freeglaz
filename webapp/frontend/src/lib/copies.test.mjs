// node src/lib/copies.test.mjs — copies: asked for, reported, estimated, apart (lot 186).
import { readFileSync } from 'node:fs';
import { dirname, join } from 'node:path';
import { fileURLToPath } from 'node:url';
import { copiesEstimate, copiesLine } from './copies.js';
import { reserveItems } from './pcl3guiParams.js';

let pass = 0, fail = 0;
const assert = (c, m) => { if (c) { pass++; } else { fail++; console.error('FAIL', m); } };
const src = join(dirname(fileURLToPath(import.meta.url)), '..');
const read = (p) => readFileSync(join(src, p), 'utf8');

const roll = { requested: 3, estimate: true, kind: 'roll', per_copy_mm: 170.2, total_mm: 510.6, width_mm: 609.6 };
const e = copiesEstimate(roll, 3, 'fr');
assert(e.key === 'print.copies_estimate_roll' && e.params.n === 3, 'roll estimate key');
assert(e.params.total === '0,51' && e.params.per === '170,2', 'roll estimate localised (fr)');
const s = copiesEstimate({ requested: 2, kind: 'sheets', sheets: 2, sheet_mm: [210, 297] }, 2, 'en');
assert(s.key === 'print.copies_estimate_sheets' && s.params.w === '210' && s.params.h === '297', 'sheets');
assert(copiesEstimate(roll, 1, 'fr') === null, 'one copy: nothing to estimate');
assert(copiesEstimate(roll, 4, 'fr') === null, 'estimate made for another number: stale, hidden');
assert(copiesEstimate(null, 3, 'fr') === null && copiesEstimate({ requested: 3 }, 3, 'fr') === null, 'no paper: none');

assert(copiesLine({ copies_requested: 1, recorded_mode: { copies: 1, sheets: 1 } }) === null, 'one copy, agreeing: no line');
assert(copiesLine({ copies_requested: 1 }) === null, 'one copy, not yet reported: no line');
const l = copiesLine({ copies_requested: 3, recorded_mode: { copies: 3, sheets: 3 } });
assert(l.requested === 3 && l.reported === 3 && l.sheets === 3, 'asked, reported, sheets kept apart');
const odd = copiesLine({ copies_requested: 2, recorded_mode: { copies: 1, sheets: 1 } });
assert(odd && odd.reported === 1, 'a difference is shown, never corrected');
assert(copiesLine({ copies_requested: 1, recorded_mode: { copies: 0, sheets: 0 } }).reported === 0, 'cancelled: 0 shown');

const r = reserveItems({ reserves: [{ code: 'copies', copies: 4 }] }, 'en');
assert(r.length === 1 && r[0].key === 'print.pcl3gui_reserve_copies' && r[0].params.n === 4, 'copies reserve');

const fr = JSON.parse(read('i18n/locales/fr.json'));
const en = JSON.parse(read('i18n/locales/en.json'));
for (const k of ['copies_estimate_roll', 'copies_estimate_sheets', 'copies_estimate_hint', 'pcl3gui_reserve_copies']) {
  assert(k in fr.print && k in en.print, `print.${k} in fr and en`);
}
for (const k of ['copies_requested', 'copies_reported', 'sheets_reported', 'copies_hint']) {
  assert(k in fr.queue && k in en.queue, `queue.${k} in fr and en`);
}
assert(/estimation/.test(fr.print.copies_estimate_roll) && /estimated/.test(en.print.copies_estimate_roll), 'an estimate, said so');
assert(!/minimum|minimale/.test(fr.print.copies_estimate_roll + fr.print.copies_estimate_hint + en.print.copies_estimate_hint),
  'no warning about a minimum cut length (not established)');
const params = read('components/Sidebar/ParamsSection.jsx');
assert(params.includes('copiesEstimate(copiesInfo') && params.includes('copies-estimate'), 'estimate under the stepper');
assert(read('components/Sidebar/Sidebar.jsx').includes('copiesInfo={file?.preview?.copies'), 'sidebar passes the estimate');
assert(read('api/client.js').includes('copies:            raw.copies || null'), 'preview mapping keeps copies');
const pop = read('components/JobQueue/JobPreviewPopover.jsx');
assert(pop.includes('copiesLine(job)') && pop.includes('job-copies'), 'queue popover shows the copies line');

console.log(`\n${pass} passed, ${fail} failed`);
if (fail) process.exit(1);
