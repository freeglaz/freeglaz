/**
 * Jobs of the queue (note 198, P9): the same presentation whatever the print path.
 *
 * Run: node webapp/frontend/src/lib/queueJob.test.mjs
 */
import { readFileSync } from 'node:fs';
import { fileURLToPath } from 'node:url';
import { dirname, join } from 'node:path';
import { parseFreeglazName, jobDisplayName, jobPath, qualityKey, mm } from './queueJob.js';

const here = dirname(fileURLToPath(import.meta.url));
const src = join(here, '..');
const repo = join(src, '..', '..', '..');
const read = (p) => readFileSync(p, 'utf-8');
let pass = 0, fail = 0;
function assert(cond, msg) { if (cond) { pass++; console.log(`  ✓ ${msg}`); } else { fail++; console.error(`  ✗ ${msg}`); } }

// 1. Names freeglaz builds (lib/z9_client: "<name> (1 page) - freeglaz", PCL3GUI token).
const lib = read(join(repo, 'lib/z9_client/printing.py')) + read(join(repo, 'lib/z9_client/pcl3gui.py'));
assert(/\(1 page\) - /.test(lib), 'the PJL format is the one the lib writes');
assert(JSON.stringify(parseFreeglazName('Portrait.tif (1 page) - freeglaz')) === JSON.stringify({ name: 'Portrait.tif', pcl3gui: false, pages: 1 }), 'PDF job');
assert(JSON.stringify(parseFreeglazName('Phare_600ppp.tif PCL3GUI (1 page) - freeglaz')) === JSON.stringify({ name: 'Phare_600ppp.tif', pcl3gui: true, pages: 1 }), 'PCL3GUI job');
for (const other of ['Poster (1 page) - HP Click', 'report.pdf', 'Portrait.tif (1 page) - freeglaz copy', ' (1 page) - freeglaz', '', null]) {
  assert(parseFreeglazName(other) === null, `a name not built by freeglaz is kept: ${JSON.stringify(other)}`);
}
assert(jobDisplayName({ name: 'Poster (1 page) - HP Click' }) === 'Poster (1 page) - HP Click', 'third-party job: its own name');
assert(jobDisplayName({ name: 'Portrait t.tif (1 page) - freeglaz', display_name: 'Portrait été.tif' }) === 'Portrait été.tif',
  'the name kept at submission first (Unicode as uploaded)');
assert(jobDisplayName({ name: 'Phare.tif PCL3GUI (1 page) - freeglaz' }) === 'Phare.tif', 'suffix taken off for display');
assert(jobPath({ pdl_name: 'PCL3GUI' }) === 'PCL3GUI' && jobPath({ pdl_name: 'pdf' }) === 'PDF' && jobPath({}) === null, 'print path from the PDL');

// 2. One quality vocabulary; lengths with the language's separator.
assert(qualityKey('Best') === 'print.quality_HIGH' && qualityKey('Normal') === 'print.quality_NORMAL'
  && qualityKey('FAST') === 'print.quality_FAST' && qualityKey('x') === null, 'printer qualities -> interface words');
assert(mm(683.4, 'fr') === '683,4' && mm(593.95, 'en') === '594', 'mm localised');

// 3. Static guarantees.
const pop = read(join(src, 'components/JobQueue/JobPreviewPopover.jsx'));
assert(!/job\.print_quality \|\| '—'/.test(pop) && /qualityKey\(/.test(pop), 'popover: quality in the interface words');
assert(/data-testid="job-technical"/.test(pop) && /technical_mode/.test(pop), 'internal mode name on the technical line only');
assert(!/print_resolution_setting, passes: rec\.passes,\s*\}\)\}\s*<\/div>\s*\)\}\s*\{\/\* Copies/.test(pop), 'the mode name is not the main line');
const item = read(join(src, 'components/JobQueue/JobItem.jsx'));
assert(/jobDisplayName\(job\)/.test(item) && /data-testid="job-path"/.test(item), 'item: document name and path');
const fr = JSON.parse(read(join(src, 'i18n/locales/fr.json'))).queue;
assert(/selon l'imprimante/.test(fr.reported_paper) && /Ni l'une ni l'autre n'est une mesure physique/.test(fr.reported_paper_hint),
  'reported paper said as reported, not measured');

console.log(`\n${pass} passed, ${fail} failed`);
if (fail) process.exit(1);
