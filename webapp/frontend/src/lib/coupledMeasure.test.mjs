/**
 * Print and measure (coupled measurement): what is offered, the steps of a running session,
 * how it ended. Run: node webapp/frontend/src/lib/coupledMeasure.test.mjs
 */
import {
  STEPS, coupledOffered, durationParts, integratedFormats, outcomeOf, parseStabMinutes,
  plainPrintOffered, printedCoupled, stepOf, warningCodes,
} from './coupledMeasure.js';

let pass = 0, fail = 0;
function assert(cond, msg) { if (cond) { pass++; console.log(`  ✓ ${msg}`); } else { fail++; console.error(`  ✗ ${msg}`); } }

const roll = { chart_id: 'CHT-1', layout: 'honeycomb', media_source: 'roll' };
const sheet = { ...roll, media_source: 'sheet' };
const ext = { ...roll, layout: 'printtarg' };

console.log('Test 1 — what is offered');
assert(coupledOffered(roll, 'z9') && coupledOffered(roll, 'z9pro'), 'roll chart: offered on the Z9 and the Z9 Pro');
assert(coupledOffered(roll, null), 'unknown family: offered, the server decides');
assert(!coupledOffered(roll, 'designjet'), 'another DesignJet: not offered');
assert(!coupledOffered(sheet, 'z9') && !coupledOffered(ext, 'z9') && !coupledOffered(null, 'z9'),
  'sheet chart, external-instrument chart, no chart: not offered');
assert(plainPrintOffered(roll, 'z9') && plainPrintOffered(roll, null), 'plain print kept on the Z9');
assert(!plainPrintOffered(roll, 'z9pro'), 'Z9 Pro: a built-in chart is only printed with its measurement');
assert(plainPrintOffered(ext, 'z9pro'), 'Z9 Pro: an external-instrument chart prints as before');
const formats = [{ key: 'a3', is_roll: false }, { key: 'roll24', is_roll: true }];
assert(integratedFormats(formats, 'z9pro').map((f) => f.key).join() === 'roll24', 'Z9 Pro: roll formats only');
assert(integratedFormats(formats, 'z9').length === 2 && integratedFormats(null, 'z9').length === 0, 'Z9: every format');

console.log('Test 2 — a chart printed for a coupled measurement');
assert(printedCoupled({ printed_coupled: true }), 'library entry');
assert(printedCoupled({ existing: { printed_coupled: true } }), 'print summary');
assert(printedCoupled({ print_params: { mode: 'coupled' } }), 'chart detail');
assert(!printedCoupled({ print_params: { pdl: 'PDF' } }) && !printedCoupled(null), 'an ordinary print');

console.log('Test 3 — stabilisation minutes');
assert(parseStabMinutes('0') === 0 && parseStabMinutes(' 10 ') === 10 && parseStabMinutes('1440') === 1440, 'integers 0–1440');
assert([' ', '', '-1', '1441', '2.5', '10min', null].every((v) => parseStabMinutes(v) === null), 'anything else refused');

console.log('Test 4 — steps of a running session');
const steps = [['starting', 'preparing'], ['preparing', 'preparing'], ['sending', 'sending'],
  ['print:PREPARING_PROCESS', 'printing'], ['print:PRINTING', 'printing'], ['measure:DRYING', 'before_measure'],
  ['measure:PREPARING_PROCESS', 'before_measure'], ['measure:SCANNING', 'measuring'], ['saving', 'saving'],
  ['finishing', 'finishing'], [undefined, 'preparing']];
for (const [phase, step] of steps) assert(stepOf({ phase }) === step, `${phase} → ${step}`);
assert(steps.every(([, s]) => STEPS.includes(s)), 'every step is listed in order');

console.log('Test 5 — how a session ended');
assert(outcomeOf({ state: 'running' }) === null && outcomeOf(null) === null, 'running: no outcome yet');
const ok = outcomeOf({ state: 'done', result: 'measured', ti3: 'a.ti3', printed: true, row_check: { status: 'ok' },
                       z9_restart_advised: true, rest: 'rest' });
assert(ok.result === 'measured' && ok.tone === 'ok' && ok.saved && ok.restartAdvised && ok.rest === 'rest', 'measured');
const doubt = outcomeOf({ state: 'done', result: 'measured', ti3: 'a.ti3', row_check: { status: 'doubtful' } });
assert(doubt.tone === 'warn' && doubt.doubtful, 'measured, rows doubtful: a warning');
assert(outcomeOf({ state: 'done', result: 'measured', ti3: 'a.ti3', print_record_error: 'x' }).tone === 'warn',
  'measured, print record not written: a warning');
const mf = outcomeOf({ state: 'error', result: 'measure_failed', printed: true });
assert(mf.result === 'measure_failed' && mf.tone === 'error' && mf.printed && !mf.saved, 'printed, not measured');
assert(outcomeOf({ state: 'error', result: 'not_sent', printed: false }).tone === 'warn', 'nothing sent: a warning');
assert(outcomeOf({ state: 'error', error: 'boom' }).result === 'indeterminate', 'unknown failure: indeterminate');

console.log('Test 6 — duration and warnings');
assert(JSON.stringify(durationParts(0)) === '{"h":0,"m":1}' && JSON.stringify(durationParts(61)) === '{"h":0,"m":2}',
  'at least one minute, rounded up');
assert(JSON.stringify(durationParts(3 * 3600 + 5 * 60)) === '{"h":3,"m":5}', 'hours and minutes');
assert(warningCodes({ warnings: [{ code: 'a' }, { code: 'b' }] }).join() === 'a,b' && warningCodes(null).length === 0,
  'the warnings seen are the warnings accepted');

console.log(`\n${pass} passed, ${fail} failed`);
if (fail) process.exit(1);
