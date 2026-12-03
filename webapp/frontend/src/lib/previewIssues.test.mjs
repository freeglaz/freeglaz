/**
 * Print preview issues: a blocked preview is "oversize" only when the backend geometry reports
 * an overflow; any other blocking reason gets its own state and label; warnings are kept apart.
 *
 * Run: node webapp/frontend/src/lib/previewIssues.test.mjs
 */
import { readFileSync } from 'node:fs';
import { fileURLToPath } from 'node:url';
import { dirname, join } from 'node:path';
import { overflowOf, hasOverflow, blockKind } from './previewIssues.js';
import { UIState, deriveUIState, isPrintable } from './state-machine.js';

const here = dirname(fileURLToPath(import.meta.url));
const src = join(here, '..');
const read = (p) => readFileSync(p, 'utf-8');
const fr = JSON.parse(read(join(src, 'i18n/locales/fr.json')));
const en = JSON.parse(read(join(src, 'i18n/locales/en.json')));

let pass = 0, fail = 0;
function assert(cond, msg) { if (cond) { pass++; console.log(`  ✓ ${msg}`); } else { fail++; console.error(`  ✗ ${msg}`); } }

// 1. Overflows from the geometry.
assert(JSON.stringify(overflowOf({ overflow_right_mm: 12.5 })) === JSON.stringify({ left: 0, top: 0, right: 12.5, bottom: 0 }), 'overflowOf reads the four sides');
assert(hasOverflow({ overflow_top_mm: 0.1 }) && !hasOverflow({ overflow_left_mm: 0 }) && !hasOverflow(undefined), 'hasOverflow');

// 2. Kinds and UI states.
assert(blockKind({ fits: true }) === 'none', 'printable preview: no block');
assert(blockKind({ fits: false, oversize: true }) === 'oversize', 'overflow: oversize');
assert(blockKind({ fits: false, oversize: false }) === 'blocked', 'other blocking reason: blocked');
const status = { paper: { id: 'x' } };
const file = (preview) => ({ info: {}, preview });
assert(deriveUIState({ status, file: file({ fits: false, oversize: true }) }) === UIState.C_OVERSIZED, 'state: C_OVERSIZED for an overflow');
assert(deriveUIState({ status, file: file({ fits: false, oversize: false }) }) === UIState.C_BLOCKED, 'state: C_BLOCKED for another reason');
assert(deriveUIState({ status, file: file({ fits: false }) }) === UIState.C_OVERSIZED, 'state: old previews without the field stay C_OVERSIZED');
assert(deriveUIState({ status, file: file({ fits: true }) }) === UIState.B_READY, 'state: ready');
assert(!isPrintable(UIState.C_BLOCKED) && !isPrintable(UIState.C_OVERSIZED), 'neither blocked state is printable');

// 3. Texts in both languages.
for (const [name, cat] of [['fr', fr], ['en', en]]) {
  const p = cat.print;
  for (const k of ['action_print_blocked', 'preview_blocked_fallback', 'preview_warnings_title_one', 'preview_warnings_title_other',
                   'action_print_oversized', 'preview_oversize_fallback']) {
    assert(typeof p[k] === 'string' && p[k].length > 0, `${name}: print.${k}`);
  }
  assert(/\{\{count\}\}/.test(p.preview_warnings_title_other), `${name}: plural title shows the count`);
  assert(p.action_print_blocked !== p.action_print_oversized, `${name}: blocked label is not the oversize one`);
}

// 4. Static guarantees in the components.
const pp = read(join(src, 'components/Viewer/PaperPreview.jsx'));
assert(/data-preview-blocking/.test(pp) && /data-preview-warnings/.test(pp), 'preview renders blocking reasons and warnings separately');
assert(/oversize && overflowParts/.test(pp), 'overflow detail only for an oversize image');
const viewer = read(join(src, 'components/Viewer/Viewer.jsx'));
assert(/warnings=\{texts\.warnings\}/.test(viewer) && /errors=\{texts\.errors\}/.test(viewer), 'viewer passes the translated errors and warnings');
const client = read(join(src, 'api/client.js'));
assert(/oversize: !fits && hasOverflow\(g\)/.test(client), 'client: oversize from the geometry overflows');

console.log(`\n${pass} passed, ${fail} failed`);
if (fail) process.exit(1);
