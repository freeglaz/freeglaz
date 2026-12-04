/**
 * Messages of the print preview (note 198): translated by code, the same for both paths.
 *  1. every code the backend can emit (services/preview_messages.py) has its sentence in
 *     fr AND en, with the same placeholders;
 *  2. levels: errors and warnings for the preview's boxes, infos apart, technical never;
 *  3. parameters formatted for the language; an unknown code keeps its English text;
 *  4. static guarantees: one ICC warning (no footer banner), no ICC line without a file.
 *
 * Run: node webapp/frontend/src/lib/previewMessages.test.mjs
 */
import { readFileSync } from 'node:fs';
import { fileURLToPath } from 'node:url';
import { dirname, join } from 'node:path';
import { messagesOf, formatParams, messageText, previewTexts } from './previewMessages.js';

const here = dirname(fileURLToPath(import.meta.url));
const src = join(here, '..');
const repo = join(src, '..', '..', '..');
const read = (p) => readFileSync(p, 'utf-8');
let pass = 0, fail = 0;
function assert(cond, msg) { if (cond) { pass++; console.log(`  ✓ ${msg}`); } else { fail++; console.error(`  ✗ ${msg}`); } }

const locales = { fr: JSON.parse(read(join(src, 'i18n/locales/fr.json'))),
                  en: JSON.parse(read(join(src, 'i18n/locales/en.json'))) };
const get = (obj, key) => key.split('.').reduce((o, k) => (o && typeof o === 'object' ? o[k] : undefined), obj);
const tFor = (loc) => (key, params = {}) => {
  const s = get(loc, key);
  if (typeof s !== 'string') return params.defaultValue ?? key;
  return s.replace(/\{\{(\w+)\}\}/g, (_, k) => (params[k] ?? `{{${k}}}`));
};
const existsFor = (loc) => (key) => typeof get(loc, key) === 'string';
const holes = (s) => [...(s || '').matchAll(/\{\{(\w+)\}\}/g)].map((m) => m[1]).sort().join(',');

// 1. The backend's codes, read from the one classification table.
const py = read(join(repo, 'webapp/backend/services/preview_messages.py'));
const table = py.slice(py.indexOf('CODES: dict[str, str] = {'), py.indexOf('LEVEL_ORDER'));
const codes = [...table.matchAll(/^\s+"([a-z0-9_]+)": "([a-z_]+)",$/gm)].map((m) => [m[1], m[2]]);
assert(codes.length >= 55, `backend codes read (${codes.length})`);
for (const [code] of codes) {
  const fr = get(locales.fr, `preview_msg.${code}`), en = get(locales.en, `preview_msg.${code}`);
  assert(typeof fr === 'string' && typeof en === 'string' && fr && en, `${code}: fr and en`);
  assert(holes(fr) === holes(en), `${code}: same placeholders in fr and en (${holes(fr) || 'none'})`);
  assert(!/note \d|§/.test(fr + en), `${code}: no laboratory reference`);
}
for (const k of ['icc_mismatch_convert', 'unknown_error', 'unknown_other', 'axis_horizontal', 'axis_vertical']) {
  assert(typeof get(locales.fr, `preview_msg.${k}`) === 'string' && typeof get(locales.en, `preview_msg.${k}`) === 'string', `${k}: fr and en`);
}
// the warning says what happens and what to do, without claiming the colours are wrong
const mm = get(locales.fr, 'preview_msg.icc_mismatch');
assert(/ne convertit pas/.test(mm) && /risquent/.test(mm) && /Réexportez/.test(mm), 'fr icc_mismatch: no conversion, a risk, the action');
assert(!/Convertir/.test(mm) && /onglet Convertir/.test(get(locales.fr, 'preview_msg.icc_mismatch_convert')), 'Convert tab named only in its variant');
assert(/charte/.test(get(locales.fr, 'preview_msg.icc_none')), 'fr icc_none: raw values may be intended (charts)');
// It may be intended, for a chart for example; it does not assume every such file is one.
for (const [lang, may, not] of [['fr', /peut être voulue/, /C'est voulu/], ['en', /may be intended/, /That is intended/]]) {
  const txt = get(locales[lang], 'preview_msg.icc_none');
  assert(may.test(txt) && !not.test(txt) && /(charte|chart)/.test(txt), `${lang} icc_none: may be intended, not assumed`);
}

// 2. Levels.
const preview = { messages: [
  { code: 'image_too_wide', level: 'error', params: { image_mm: 700.04, printable_mm: 599.6 }, text: 'Image too wide' },
  { code: 'icc_mismatch', level: 'warning', params: {}, text: 'File ICC profile differs' },
  { code: 'long_preparation', level: 'info', params: { seconds: 300 }, text: 'Long preparation' },
  { code: 'pcl3gui_not_qualified', level: 'technical', params: {}, text: 'PCL3GUI (experimental)… note 196 §21' },
] };
assert(messagesOf(preview, 'error').length === 1 && messagesOf(preview, 'technical').length === 1, 'messagesOf by level');
assert(messagesOf(null, 'error').length === 0, 'messagesOf without a preview');
for (const lang of ['fr', 'en']) {
  const t = tFor(locales[lang]), ex = existsFor(locales[lang]);
  const out = previewTexts(t, ex, preview, lang, { convertTab: false });
  assert(out.errors.length === 1 && out.warnings.length === 1 && out.infos.length === 1, `${lang}: one error, one warning, one info`);
  const all = JSON.stringify(out);
  assert(!/note 196|§|experimental|expérimental/.test(all), `${lang}: technical messages never reach the preview`);
  assert(!/\{\{/.test(all), `${lang}: every placeholder filled`);
  if (lang === 'fr') {
    assert(/700\s*mm pour 599,6\s*mm/.test(out.errors[0].text), `fr: mm formatted (${out.errors[0].text.slice(0, 60)})`);
    assert(/5\s*min/.test(out.infos[0].text), `fr: duration formatted (${out.infos[0].text})`);
  }
  const conv = previewTexts(t, ex, preview, lang, { convertTab: true });
  assert(conv.warnings[0].text !== out.warnings[0].text, `${lang}: the Convert variant when the tab is shown`);
}

// 3. Parameters and unknown codes.
const f = formatParams({ ppi: 599.6, x_mm: 12.34, need_bytes: 2.5e9, n: 3, folder: '/x' }, 'fr');
assert(f.ppi === '599,6' && f.x_mm === '12,3' && /2,5\s*Go/.test(f.need_bytes) && f.n === '3' && f.folder === '/x', `formatParams fr (${JSON.stringify(f)})`);
{
  const t = tFor(locales.fr), ex = existsFor(locales.fr);
  const unknownErr = messageText(t, ex, { code: 'brand_new', level: 'error', params: {}, text: 'Something new' }, 'fr');
  assert(unknownErr.includes('Something new') && unknownErr.startsWith('Impression impossible'), 'unknown error: generic sentence with the English text');
  const q = messageText(t, ex, { code: 'quantizer_unavailable', level: 'error', params: { method: 'ostromoukhov' }, text: 'x' }, 'fr');
  assert(q.includes('Ostromoukhov'), `quantizer named by its label (${q})`);
  const axis = messageText(t, ex, { code: 'pcl3gui_no_resolution', level: 'error', params: { axis: 'vertical' }, text: 'x' }, 'fr');
  assert(axis.includes('verticale'), `axis translated (${axis})`);
}

// 4. Static guarantees.
const button = read(join(src, 'components/Sidebar/PrintButton.jsx'));
assert(!/mismatch_banner/.test(button) && !/AlertTriangle/.test(button), 'no ICC banner in the footer: the preview warns once');
const card = read(join(src, 'components/PaperCard/PaperCard.jsx'));
assert(/hasFile && iccStatus === 'none'/.test(card) && /\{hasFile && \(\s*<IccBadge/.test(card), 'paper card: no ICC line without a file');
const viewer = read(join(src, 'components/Viewer/Viewer.jsx'));
assert(/previewTexts\(/.test(viewer) && !/warnings=\{file\.preview\.warnings\}/.test(viewer), 'viewer: translated messages, never the raw texts');
const pp = read(join(src, 'components/Viewer/PaperPreview.jsx'));
assert(/data-preview-infos/.test(pp), 'preview: infos apart from the warnings');

console.log(`\n${pass} passed, ${fail} failed`);
if (fail) process.exit(1);
