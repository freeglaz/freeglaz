// node src/lib/orientation.test.mjs — the preview turns the content the way the print does.
import { readFileSync } from 'node:fs';
import { dirname, join } from 'node:path';
import { fileURLToPath } from 'node:url';
import { previewRotation, nextOrientation } from './orientation.js';

let pass = 0, fail = 0;
const assert = (c, m) => { if (c) { pass++; } else { fail++; console.error('FAIL', m); } };
const src = join(dirname(fileURLToPath(import.meta.url)), '..');
const read = (p) => readFileSync(join(src, p), 'utf8');

// np.rot90(k=1) turns counter-clockwise; a positive CSS angle turns clockwise.
assert(previewRotation(0) === 'rotate(0deg)', '0: no turn');
assert(previewRotation(90) === 'rotate(-90deg)', '90: counter-clockwise, like np.rot90(k=1)');
assert(previewRotation(180) === 'rotate(-180deg)', '180');
assert(previewRotation(270) === 'rotate(-270deg)', '270: counter-clockwise, like np.rot90(k=3)');
assert(previewRotation(undefined) === 'rotate(0deg)' && previewRotation(450) === 'rotate(-90deg)', 'normalised');
assert([0, 90, 180, 270].map(nextOrientation).join() === '90,180,270,0', 'button: 0 -> 90 -> 180 -> 270 -> 0');

// A turn of (x, y) by the CSS angle matches np.rot90 on image axes (y down): for 90, the
// top-left corner of a W x H image goes to the bottom-left of the H x W result.
const cssTurn = (deg, x, y) => {             // CSS rotate about the origin, y axis pointing down
  const r = (deg * Math.PI) / 180;
  return [Math.round(x * Math.cos(r) - y * Math.sin(r)), Math.round(x * Math.sin(r) + y * Math.cos(r))];
};
const [tx, ty] = cssTurn(-90, 1, 0);         // a point to the right of the centre
assert(tx === 0 && ty === -1, 'rotate(-90deg): the right side goes up, as np.rot90(k=1)');

const preview = read('components/Viewer/PaperPreview.jsx');
assert(preview.includes('previewRotation(orientation)') && !preview.includes('rotate(${orientation}deg)'),
  'PaperPreview turns by previewRotation, not by +orientation');
const adv = read('components/Sidebar/AdvancedSection.jsx');
assert(adv.includes('RotateCcw') && !adv.includes('RotateCw'), 'rotate button: counter-clockwise arrow');
const fr = JSON.parse(read('i18n/locales/fr.json')).print;
const en = JSON.parse(read('i18n/locales/en.json')).print;
assert(/sens inverse des aiguilles/.test(fr.advanced_orientation_tooltip), 'tooltip says the direction (fr)');
assert(/counter-clockwise/.test(en.advanced_orientation_tooltip), 'tooltip says the direction (en)');
const app = read('App.jsx');
assert(app.includes('nextOrientation('), 'App uses nextOrientation for the button');

console.log(`\n${pass} passed, ${fail} failed`);
if (fail) process.exit(1);
