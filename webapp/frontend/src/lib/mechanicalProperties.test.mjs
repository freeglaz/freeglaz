/**
 * Tests of lib/mechanicalProperties.js (mechanical paper properties: DesignJet Z9 only, no
 * form default standing in for a value the printer did not report — note 191), plus static
 * checks of the two components and of the fr/en catalogs.
 * Run: node webapp/frontend/src/lib/mechanicalProperties.test.mjs
 */
import { readFileSync } from 'node:fs';
import { fileURLToPath } from 'node:url';
import { dirname, join } from 'node:path';
import {
  DRY_TIME_FACTORS, EMPTY_FORM, FIELD_LABEL_KEYS, MECHANICAL_FIELDS, apiErrorText, buildApplyBody,
  buildRestoreBody, canApply, dryTimeOptions, formValuesFrom, mechanicalEditable, mechanicalState, missingFields,
} from './mechanicalProperties.js';

let pass = 0, fail = 0;
function assert(cond, msg) { if (cond) { pass++; console.log(`  ✓ ${msg}`); } else { fail++; console.error(`  ✗ ${msg}`); } }

// Shapes returned by GET /api/papers/{id}/mechanical-properties.
const Z9_OK = { supported: true, family: 'z9', serial: 'S1', pen_to_rib: 'HIGH', dry_time_preset: 'DT_A',
  dry_time_factor: 100, star_wheel_pos: 'LOW', cutter: false, missing: [], complete: true, editable: true };
const Z9_PARTIAL = { ...Z9_OK, pen_to_rib: null, missing: ['pen_to_rib'], complete: false, editable: false };
const PRO = { supported: false, editable: false, family: 'z9pro', reason: 'unsupported_model' };

console.log('Test 1 — allow-list of families');
assert(mechanicalEditable('z9'), 'Z9 editable');
assert(!mechanicalEditable('z9pro') && !mechanicalEditable('designjet') && !mechanicalEditable(null)
  && !mechanicalEditable(undefined), 'Z9 Pro, other DesignJet, unknown: not editable');

console.log('Test 2 — UI state of a read');
assert(mechanicalState({ data: null, error: null, loading: true }) === 'loading', 'initial read in progress → loading');
assert(mechanicalState({ data: null, error: null, loading: false }) === 'loading', 'nothing yet → loading');
assert(mechanicalState({ data: null, error: 'HTTP 502', loading: false }) === 'error', 'failed read → error');
assert(mechanicalState({ data: PRO, error: null, loading: false }) === 'unsupported', 'Z9 Pro → unsupported');
assert(mechanicalState({ data: { ...Z9_OK, family: 'z9pro' }, error: null, loading: false }) === 'unsupported',
  'a "supported" answer for a non-Z9 family is still unsupported');
assert(mechanicalState({ data: Z9_PARTIAL, error: null, loading: false }) === 'incomplete', 'property absent → incomplete');
assert(mechanicalState({ data: Z9_OK, error: null, loading: false }) === 'ready', 'complete Z9 read → ready');
assert(missingFields(Z9_PARTIAL).join() === 'pen_to_rib' && missingFields(Z9_OK).length === 0, 'missing fields listed');

console.log('Test 3 — no default value in the form');
const empty = formValuesFrom(null);
assert(Object.values(empty).every((v) => v === null), 'no data → every field null');
assert(JSON.stringify(EMPTY_FORM) === JSON.stringify(empty), 'EMPTY_FORM is all null');
const partial = formValuesFrom(Z9_PARTIAL);
assert(partial.penToRib === null && partial.dryTimeFactor === 100 && partial.starWheels === 'LOW' && partial.cutter === false,
  'absent field stays null, the others are the printer values (cutter false kept, not defaulted to true)');
assert(formValuesFrom({ ...Z9_OK, dry_time_factor: '100' }).dryTimeFactor === null, 'non-integer drying factor → null');

console.log('Test 4 — request body and apply guard');
const full = formValuesFrom(Z9_OK);
const body = buildApplyBody(full, 'S1');
assert(body && body.pen_to_rib === 'HIGH' && body.dry_time_factor === 100 && body.star_wheels_position === 'LOW'
  && body.cutter_enabled === false && body.expected_serial === 'S1', 'complete form → full body with the serial');
assert(buildApplyBody(partial, 'S1') === null, 'a missing field → no body');
assert(buildApplyBody(full, null) === null && buildApplyBody(full, '') === null, 'no serial (form never read) → no body');
assert(buildApplyBody(EMPTY_FORM, 'S1') === null, 'empty form → no body');
assert(!canApply({ state: 'loading', values: full, serial: 'S1', applying: false }), 'cannot apply while the read is in progress');
assert(!canApply({ state: 'error', values: full, serial: 'S1', applying: false }), 'cannot apply after a failed read');
assert(!canApply({ state: 'incomplete', values: full, serial: 'S1', applying: false }), 'cannot apply when the printer omitted a field');
assert(!canApply({ state: 'unsupported', values: full, serial: 'S1', applying: false }), 'cannot apply outside the Z9');
assert(!canApply({ state: 'ready', values: full, serial: 'S1', applying: true }), 'cannot apply twice');
assert(canApply({ state: 'ready', values: full, serial: 'S1', applying: false }), 'can apply after a complete Z9 read');

console.log('Test 4 bis — restore body carries the serial of the read');
assert(JSON.stringify(buildRestoreBody('TESTZ9SERIAL1')) === '{"expected_serial":"TESTZ9SERIAL1"}', 'restore body');
assert(buildRestoreBody(undefined) === null && buildRestoreBody(null) === null
  && buildRestoreBody('') === null && buildRestoreBody('   ') === null, 'no restore without the serial of a read');

console.log('Test 5 — drying time choices keep the printer value');
assert(dryTimeOptions(100).join() === DRY_TIME_FACTORS.join(), 'standard value → the four standard choices');
assert(dryTimeOptions(110).join() === '0,50,100,150,110', 'non-standard printer value offered so it can be preserved');
assert(dryTimeOptions(null).join() === DRY_TIME_FACTORS.join(), 'no value → the four standard choices');

console.log('Test 6 — API error text');
assert(apiErrorText('boom', 502) === 'boom', 'string detail');
assert(apiErrorText({ code: 'printer_changed', message: 'Reopen the form.' }, 409) === 'Reopen the form.', 'structured detail');
assert(apiErrorText(undefined, 503) === 'HTTP 503', 'no detail');

console.log('Test 7 — static checks of the components and catalogs');
const here = dirname(fileURLToPath(import.meta.url));
const src = join(here, '..');
const wizard = readFileSync(join(src, 'components/ModifyMechanicalWizard/ModifyMechanicalWizard.jsx'), 'utf8');
const section = readFileSync(join(src, 'components/Papers/detail/MechanicalPropertiesSection.jsx'), 'utf8');
for (const [name, code] of [['wizard', wizard], ['section', section]]) {
  assert(!/\|\|\s*'(LOW|INTERMEDIATE|pen_to_rib_LOW|dry_time_100|star_wheels_INTERMEDIATE)'/.test(code)
    && !/\?\?\s*(100|true)\b/.test(code), `${name}: no fallback value standing in for a missing field`);
}
assert(!/useState\('(LOW|INTERMEDIATE)'\)|useState\(100\)|useState\(true\)/.test(wizard), 'wizard: form state starts without defaults');
assert(/disabled: !applicable/.test(wizard) && (wizard.match(/disabled: !applicable/g) || []).length === 2,
  'wizard: Next and Apply both disabled unless canApply');
assert(/state !== 'ready' \|\| !body/.test(wizard), 'wizard: apply handler re-checks state and body');
assert(/canModify = paper\?\.custom && onModify && \(state === 'ready' \|\| state === 'incomplete'\)/.test(section),
  'section: Modify only after a Z9 read (never on an unsupported model)');
assert(/buildRestoreBody\(original\?\.serial\)/.test(wizard) && /restoreDefaultPreset\(paper\.mediaid, body\)/.test(wizard)
  && /\|\| !body\) return;/.test(wizard), 'wizard: restore sends the serial of the read, never without it');
const fr = JSON.parse(readFileSync(join(src, 'i18n/locales/fr.json'), 'utf8'));
const en = JSON.parse(readFileSync(join(src, 'i18n/locales/en.json'), 'utf8'));
const keys = [
  ['papers', 'mech', 'unsupported_model'], ['papers', 'mech', 'load_error'], ['papers', 'mech', 'incomplete'],
  ['papers', 'mech', 'missing_value'], ['modify_mechanical', 'loading'], ['modify_mechanical', 'load_error'],
  ['modify_mechanical', 'unsupported_model'], ['modify_mechanical', 'incomplete'],
  ...Object.values(FIELD_LABEL_KEYS).map((k) => k.split('.')),
];
const get = (o, path) => path.reduce((x, k) => (x == null ? x : x[k]), o);
for (const k of keys) {
  assert(typeof get(fr, k) === 'string' && typeof get(en, k) === 'string', `fr/en: ${k.join('.')}`);
}
assert(MECHANICAL_FIELDS.every((f) => FIELD_LABEL_KEYS[f]), 'every field has a label key');

console.log(`\n${pass} passed, ${fail} failed`);
if (fail) process.exit(1);
