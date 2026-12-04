/**
 * Unit tests for the print engine setting (default + read/write contract), like
 * useShowConvertTab.test.mjs. Run: node webapp/frontend/src/hooks/usePrintEngine.test.mjs
 */
import { getStoredPrintEngine } from './usePrintEngine.js';
import { safeLocalSet } from '../lib/safeLocalStorage.js';

const KEY = 'freeglaz.printEngine';
let pass = 0, fail = 0;
function assert(cond, msg) {
  if (cond) { pass++; console.log(`  ✓ ${msg}`); }
  else { fail++; console.error(`  ✗ ${msg}`); }
}
function makeLS() {
  const m = new Map();
  return { getItem: (k) => (m.has(k) ? m.get(k) : null), setItem: (k, v) => m.set(k, String(v)),
           removeItem: (k) => m.delete(k) };
}
delete globalThis.localStorage;
assert(getStoredPrintEngine() === 'PDF', 'PDF when localStorage is absent');
globalThis.localStorage = makeLS();
assert(getStoredPrintEngine() === 'PDF', 'PDF for an existing installation (key never written)');
safeLocalSet(KEY, 'PCL3GUI');
assert(getStoredPrintEngine() === 'PCL3GUI', 'PCL3GUI kept once chosen');
safeLocalSet(KEY, 'PDF');
assert(getStoredPrintEngine() === 'PDF', 'PDF kept once chosen');
safeLocalSet(KEY, 'pcl3gui-typo');
assert(getStoredPrintEngine() === 'PDF', 'an unknown value reads as PDF, the default');
console.log(`\n${pass} passed, ${fail} failed`);
if (fail) process.exit(1);
