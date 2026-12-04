/**
 * PCL3GUI quantisation selector: methods mirror the backend, mapping to the backend
 * parameter, translations in fr.json and en.json.
 *
 * Run: node webapp/frontend/src/lib/quantization.test.mjs
 */
import { readFileSync } from 'node:fs';
import { fileURLToPath } from 'node:url';
import { dirname, join } from 'node:path';
import { QUANTIZATION_METHODS, DEFAULT_QUANTIZATION, backendQuantization, quantizationState } from './quantization.js';

const here = dirname(fileURLToPath(import.meta.url));
const src = join(here, '..');
const repo = join(src, '..', '..', '..');
const read = (p) => readFileSync(p, 'utf-8');
const fr = JSON.parse(read(join(src, 'i18n/locales/fr.json')));
const en = JSON.parse(read(join(src, 'i18n/locales/en.json')));

let pass = 0, fail = 0;
function assert(cond, msg) { if (cond) { pass++; console.log(`  ✓ ${msg}`); } else { fail++; console.error(`  ✗ ${msg}`); } }

// 1. Same methods, same order, same default as the backend.
const py = read(join(repo, 'lib/z9_client/quantize.py'));
const consts = Object.fromEntries([...py.matchAll(/^([A-Z_]+) = "([a-z_]+)"$/gm)].map((m) => [m[1], m[2]]));
const methodsLine = py.match(/^METHODS = \(([^)]*)\)$/m)[1].split(',').map((s) => s.trim()).filter(Boolean);
assert(JSON.stringify(methodsLine.map((n) => consts[n])) === JSON.stringify(QUANTIZATION_METHODS),
  'QUANTIZATION_METHODS mirrors quantize.METHODS');
assert(consts[py.match(/^DEFAULT_METHOD = ([A-Z_]+)$/m)[1]] === DEFAULT_QUANTIZATION, 'same default as the backend');
const model = read(join(repo, 'webapp/backend/models.py'));
const lit = model.match(/quantization: Literal\[([^\]]*)\] = "([a-z_]+)"/);
assert(lit && JSON.stringify(lit[1].split(',').map((s) => s.trim().replace(/"/g, ''))) === JSON.stringify(QUANTIZATION_METHODS)
  && lit[2] === DEFAULT_QUANTIZATION, 'PrintParams.quantization accepts the same values, same default');

// 2. Mapping to the backend parameter.
assert(backendQuantization({ pdl: 'PDF', quantization: 'ostromoukhov' }) === 'round', 'PDF path: always the default');
assert(backendQuantization({ pdl: 'PCL3GUI', quantization: 'ostromoukhov' }) === 'ostromoukhov', 'PCL3GUI: the chosen method');
assert(backendQuantization({ pdl: 'PCL3GUI' }) === 'round', 'PCL3GUI without a choice: the default');
assert(backendQuantization({ pdl: 'PCL3GUI', quantization: 'bogus' }) === 'bogus', 'unknown value sent as is (the backend refuses it)');

// 3. Labels and descriptions in both languages.
for (const [name, cat] of [['fr', fr], ['en', en]]) {
  const p = cat.print || {};
  assert(typeof p.advanced_quantization === 'string' && p.advanced_quantization, `${name}: selector label`);
  for (const m of QUANTIZATION_METHODS) {
    assert(typeof p[`advanced_quantization_${m}`] === 'string' && p[`advanced_quantization_${m}`], `${name}: label of ${m}`);
    assert(typeof p[`advanced_quantization_${m}_hint`] === 'string' && p[`advanced_quantization_${m}_hint`], `${name}: description of ${m}`);
  }
}
// The triangular description must keep its documented cost visible.
for (const [name, cat] of [['fr', fr], ['en', en]]) {
  const h = cat.print.advanced_quantization_bluenoise_tri_hint;
  assert(/25 %/.test(h), `${name}: triangular cost stated (changed exact values)`);
}
for (const [name, cat, native] of [['fr', fr, /8 bits natif/], ['en', en, /native 8-bit/]]) {
  for (const m of QUANTIZATION_METHODS) {
    assert(native.test(cat.print[`advanced_quantization_${m}_hint`]), `${name}: ${m} says native 8-bit files are sent as they are`);
  }
}

// 4. The control only where something is reduced (note 198): a 16-bit source on PCL3GUI.
assert(quantizationState('PDF', 16) === 'hidden' && quantizationState('PDF', 8) === 'hidden', 'PDF: no control');
assert(quantizationState('PCL3GUI', 16) === 'active', 'PCL3GUI 16-bit: the four methods');
assert(quantizationState('PCL3GUI', 8) === 'not_needed', 'PCL3GUI 8-bit: nothing to reduce');
assert(quantizationState('PCL3GUI', null) === 'active', 'before the first preview: not disabled on a guess');
// the choice is kept and sent as before: what the backend receives does not depend on the depth
assert(backendQuantization({ pdl: 'PCL3GUI', quantization: 'bluenoise_tri' }) === 'bluenoise_tri', 'choice kept for an 8-bit file too');
{
  const adv = read(join(src, 'components/Sidebar/AdvancedSection.jsx'));
  assert(/quantizationState\(/.test(adv) && /data-state=\{quant\}/.test(adv), 'control state from the source depth');
  assert(/<Select value=\{method\} disabled/.test(adv), '8-bit: shown disabled');
  assert(!/upd\(\{ quantization: DEFAULT_QUANTIZATION/.test(adv) && !/quantization: 'round'/.test(adv), 'the method is never reset');
  for (const [name, cat] of [['fr', fr], ['en', en]]) {
    for (const k of ['advanced_quantization_not_needed', 'advanced_quantization_not_needed_value']) {
      assert(typeof cat.print[k] === 'string' && cat.print[k], `${name}: ${k}`);
    }
  }
  assert(/aucune réduction/.test(fr.print.advanced_quantization_not_needed) && /no reduction/.test(en.print.advanced_quantization_not_needed), 'says no reduction is needed');
}

console.log(`\n${pass} passed, ${fail} failed`);
if (fail) process.exit(1);
