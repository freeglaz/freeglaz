/**
 * One Gloss Enhancer policy for Convert and Print (note 198, §14).
 *
 * Run: node webapp/frontend/src/lib/glossPolicy.test.mjs
 */
import { readFileSync } from 'node:fs';
import { fileURLToPath } from 'node:url';
import { dirname, join } from 'node:path';
import {
  GLOSS_DEFAULT, glossCapable, conversionGloss, glossState, convertGlossDefault, mergeParams,
} from './glossPolicy.js';

const here = dirname(fileURLToPath(import.meta.url));
const src = join(here, '..');
const read = (p) => readFileSync(join(src, p), 'utf-8');
let pass = 0, fail = 0;
function assert(cond, msg) { if (cond) { pass++; console.log(`  ✓ ${msg}`); } else { fail++; console.error(`  ✗ ${msg}`); } }
const eq = (a, b) => JSON.stringify(a) === JSON.stringify(b);

const glossy = { mediaid: 'A1', gloss_enhancer_supported: true };
const matte = { mediaid: 'B2', gloss_enhancer_supported: false };
const unknown = { mediaid: 'C3' };
const conv = (ge, paper = 'A1') => ({ kind: 'icc_conversion', gloss_enhancer: ge, paper: { id: paper, name: 'x' } });

// 1. Capability and the default, as before the fix on Print.
assert(GLOSS_DEFAULT === 'image', 'default on a capable paper: On the image (unchanged)');
assert(glossCapable(glossy) && !glossCapable(matte) && !glossCapable(unknown) && !glossCapable(null),
  'capable only when the printer says so (unknown = not offered)');
assert(eq(glossState({ paper: glossy }), { value: 'image', source: 'default', conversion: null, conflict: false }),
  'capable paper, no choice, no conversion: on');
assert(glossState({ paper: null }).value === 'image', 'status not read yet: as before');
assert(glossState({ paper: matte }).value === 'off' && glossState({ paper: matte }).source === 'unsupported',
  'paper without the Gloss Enhancer: off');
assert(glossState({ paper: unknown, choice: 'image' }).value === 'off', 'unknown capability: off whatever the choice');

// 2. The file's conversion, read from its provenance (never from a profile name).
assert(conversionGloss(conv('OFF'), glossy) === 'off' && conversionGloss(conv('FULLPAGE'), glossy) === 'image',
  'the conversion setting, from the provenance');
assert(conversionGloss(conv('OFF', 'ZZ'), glossy) === null, 'converted for another paper: not applied');
assert(conversionGloss({ kind: 'other', gloss_enhancer: 'OFF', paper: { id: 'A1' } }, glossy) === null
  && conversionGloss(null, glossy) === null && conversionGloss(conv('OFF'), null) === null,
  'no conversion, or no paper: nothing');
assert(eq(glossState({ paper: glossy, provenance: conv('OFF') }),
  { value: 'off', source: 'conversion', conversion: 'off', conflict: false }),
  'converted GE OFF, no explicit choice: Print takes OFF');
assert(glossState({ paper: glossy, provenance: conv('OFF', 'ZZ') }).value === 'image',
  'converted for another paper: the paper default (the ICC comparison says the rest)');
assert(eq(glossState({ paper: matte, provenance: conv('OFF', 'B2') }),
  { value: 'off', source: 'unsupported', conversion: 'off', conflict: false }), 'matte paper: off, no conflict');

// 3. An explicit choice is kept; a difference with the conversion is a conflict, said.
assert(eq(glossState({ paper: glossy, choice: 'off', provenance: conv('FULLPAGE') }),
  { value: 'off', source: 'choice', conversion: 'image', conflict: true }), 'explicit OFF, converted ON: kept, conflict');
assert(glossState({ paper: glossy, choice: 'image', provenance: conv('FULLPAGE') }).conflict === false,
  'explicit choice equal to the conversion: no conflict');
assert(glossState({ paper: glossy, choice: 'off' }).conflict === false, 'no conversion: no conflict');

// 4. Convert starts from the setting the user would print with.
assert(convertGlossDefault(glossy) === 'FULLPAGE', 'Convert, capable paper: GE ON (as Print)');
assert(convertGlossDefault(glossy, 'off') === 'OFF', 'Convert after an explicit Print OFF: OFF');
assert(convertGlossDefault(matte) === 'OFF' && convertGlossDefault(unknown, 'image') === 'OFF'
  && convertGlossDefault(null) === 'OFF', 'Convert, paper without the Gloss Enhancer or unknown: OFF');

// 5. Settings changes: only a different Gloss Enhancer value becomes a choice.
assert(eq(mergeParams({ gloss: null, quality: 'HIGH' }, { gloss: 'image', quality: 'FAST' }, 'image'),
  { gloss: null, quality: 'FAST' }), 'changing the quality makes no Gloss Enhancer choice');
assert(mergeParams({ gloss: null }, { gloss: 'off' }, 'image').gloss === 'off', 'clicking Off: an explicit choice');
assert(mergeParams({ gloss: 'off' }, { gloss: 'off', copies: 2 }, 'off').gloss === 'off', 'the choice stays');

// 6. Wiring: one policy in both tabs, the shown value is the one sent.
{
  const app = read('App.jsx');
  assert(/DEFAULT_PARAMS = \{ gloss: null,/.test(app), 'no Gloss Enhancer choice at start');
  assert(/glossState\(\{\s*paper: status\?\.paper, choice: params\.gloss, provenance: file\?\.info\?\.provenance/.test(app),
    'Print: the paper, the choice and the loaded file\'s provenance');
  assert((app.match(/toBackendParams\(paramsEff,/g) || []).length === 2 && !/toBackendParams\(params, advancedEff/.test(app),
    'the preview and the print send the value shown');
  assert(!/setParams\(\(p\) => \(\{ \.\.\.p, gloss: 'off' \}\)\)/.test(app), 'no value forced into the choice');
  assert(/printGlossChoice=\{params\.gloss\}/.test(app), 'Convert told the Print choice');
  const cv = read('components/Convert/ConvertPage.jsx');
  assert(/geChoice \?\? convertGlossDefault\(paper, printGlossChoice\)/.test(cv) && /disabled=\{!geSupported\}/.test(cv),
    'Convert: same default, disabled without the Gloss Enhancer');
  assert(/print\.gloss_enhancer_option_image/.test(cv) && !/convert\.ge_on/.test(cv), 'Convert: the Print labels');
  assert(/gloss_enhancer: ge,/.test(cv), 'Convert sends the value shown');
  const ps = read('components/Sidebar/ParamsSection.jsx');
  assert(/data-testid="gloss-note"/.test(ps) && /data-testid="gloss-take-conversion"/.test(ps), 'Print: the note and the way out');
  const fr = JSON.parse(read('i18n/locales/fr.json'));
  const en = JSON.parse(read('i18n/locales/en.json'));
  for (const k of ['gloss_as_conversion', 'gloss_conversion_differs', 'gloss_take_conversion']) {
    assert(k in fr.print && k in en.print, `print.${k} in fr and en`);
  }
  assert('error_gloss_not_supported' in fr.convert && 'error_gloss_not_supported' in en.convert, 'convert error code translated');
  assert(!('ge_on' in fr.convert) && !('ge_off' in en.convert), 'the old Convert labels are gone');
  const td = read('components/Sidebar/TechnicalDetails.jsx');
  assert(/ge: t\(`print\.gloss_enhancer_option_\$\{conv\.gloss_enhancer === 'FULLPAGE' \? 'image' : 'off'\}`\)/.test(td)
    && /« \{\{ge\}\} »/.test(fr.print.details_file_converted_value), 'the conversion line uses the setting\'s words');
}

// 7. A print refused because the Gloss Enhancer is not confirmed (§14): translated like the
//    preview's messages, the file and the settings kept; never a "sent" toast.
{
  const hook = read('hooks/usePrintJob.js');
  const app = read('App.jsx');
  assert(/setErrorCode\(ev\.data\?\.message_code \|\| null\)/.test(hook), 'the hook keeps the refusal code');
  assert(/setErrorParams\(ev\.data\?\.message_params \|\| null\)/.test(hook), 'the hook keeps its figures');
  assert(/messageText\(t, \(k\) => i18n\.exists\(k\),\s*\{ code: jobErrorCode, level: 'error', text: jobError, params: jobErrorParams \|\| \{\} \}/.test(app),
    'App translates it with the preview messages, with its figures');
  const fr = JSON.parse(read('i18n/locales/fr.json')).preview_msg;
  const en = JSON.parse(read('i18n/locales/en.json')).preview_msg;
  assert(/n'a pas été envoyée/.test(fr.gloss_unverified) && /n'a pas répondu/.test(fr.gloss_unverified)
    && /not sent/.test(en.gloss_unverified), 'unverified: not sent, the printer did not answer');
  assert(/ne supporte pas/.test(fr.gloss_unsupported) && /« Désactivé »/.test(fr.gloss_unsupported)
    && /does not support/.test(en.gloss_unsupported), 'unsupported: said, with the way to print without it');
  assert(!/ne supporte pas/.test(fr.gloss_unverified), 'a failed read is not called an incompatibility');
}

// 8. The same refusal of a chart print (409 {code, message}, routes/charts.py): the wizard shows
//    it through errorText, translated in French and English, never the backend's English text.
{
  const { errorText } = await import('./errorText.js');
  const { printCheck } = await import('./profilingStrategy.js');
  const cat = (lang) => JSON.parse(read(`i18n/locales/${lang}.json`));
  // i18next semantics: the catalog's string when the key exists, otherwise the defaultValue.
  const tOf = (c) => (key, opts = {}) => key.split('.').reduce((o, k) => (o == null ? o : o[k]), c)
    ?? opts.defaultValue ?? key;
  const backend = {
    gloss_unverified: 'The Gloss Enhancer could not be verified for this paper (the printer did not answer).',
    gloss_unsupported: 'The printer reports that this paper does not support the Gloss Enhancer.',
  };
  const wizard = read('components/Charts/ArgyllProfileWizard.jsx');
  assert(/const pc = printCheck\(e\);[\s\S]{0,400}else setError\(errorText\(e, t\)\);/.test(wizard),
    'the chart wizard shows a print refusal with errorText');
  for (const code of ['gloss_unverified', 'gloss_unsupported']) {
    const e = Object.assign(new Error(backend[code]), { status: 409, detail: { code, message: backend[code] } });
    assert(printCheck(e) === null, `${code}: not taken for a profiling-condition check`);
    const shown = { fr: errorText(e, tOf(cat('fr'))), en: errorText(e, tOf(cat('en'))) };
    assert(shown.fr === cat('fr').errors[code] && shown.en === cat('en').errors[code]
      && shown.fr !== backend[code] && shown.fr !== shown.en, `${code}: translated for the chart, FR and EN`);
    assert(/charte n'a pas été imprimée/.test(shown.fr) && /chart was not printed/.test(shown.en),
      `${code}: says the chart was not printed`);
  }
  const fr = cat('fr').errors;
  assert(/n'a pas répondu/.test(fr.gloss_unverified) && !/ne supporte pas/.test(fr.gloss_unverified),
    'chart, unverified: the printer did not answer, not called an incompatibility');
  assert(/ne supporte pas/.test(fr.gloss_unsupported) && !/Désactivé/.test(fr.gloss_unsupported),
    'chart, unsupported: said; the chart\'s Gloss Enhancer is not switched at print time');
}

// 9. A capability the printer could not be asked (note 198 §14.7): said as unknown in Convert
//    and Print, never as "does not support"; still not offered (OFF); the conversion's refusal
//    says it in French and English.
{
  const { glossCapability, glossUnavailableKey } = await import('./glossPolicy.js');
  const { convertErrorText } = await import('./convertJob.js');
  const fr = JSON.parse(read('i18n/locales/fr.json'));
  const en = JSON.parse(read('i18n/locales/en.json'));
  const unread = { mediaid: 'D4', gloss_enhancer_supported: false, gloss_enhancer_capability: 'unknown' };
  assert(glossCapability(glossy) === 'supported' && glossCapability(matte) === 'unsupported'
    && glossCapability(unread) === 'unknown' && glossCapability(unknown) === 'unknown'
    && glossCapability({ ...glossy, gloss_enhancer_capability: 'supported' }) === 'supported',
    'three states, from the backend field or, without it, the boolean');
  assert(!glossCapable(unread) && convertGlossDefault(unread) === 'OFF'
    && glossState({ paper: unread }).value === 'off', 'unknown: still not offered, OFF (protections kept)');
  assert(glossUnavailableKey(unread) === 'print.gloss_enhancer_help_unknown'
    && glossUnavailableKey(matte) === 'print.gloss_enhancer_help_unsupported'
    && glossUnavailableKey(null) === 'print.gloss_enhancer_help_unsupported',
    'the help line by its cause (no paper read yet: as before)');
  assert(/help=\{geSupported \? t\('convert\.ge_help'\) : t\(glossUnavailableKey\(paper\)\)\}/
    .test(read('components/Convert/ConvertPage.jsx')), 'Convert says the cause');
  assert(/glossUnavailableKey=\{glossUnavailableKey\(paper\)\}/.test(read('components/Sidebar/Sidebar.jsx'))
    && /t\(glossUnavailableKey \|\| 'print\.gloss_enhancer_help_unsupported'\)/
      .test(read('components/Sidebar/ParamsSection.jsx')), 'Print says the cause');
  assert(/gloss_enhancer_capability: lp\.gloss_enhancer_capability/.test(read('api/client.js')),
    'the status mapping carries the capability');
  const hu = [fr.print.gloss_enhancer_help_unknown, en.print.gloss_enhancer_help_unknown];
  assert(/n'a pas répondu/.test(hu[0]) && /did not answer/.test(hu[1])
    && !/ne supporte pas/.test(hu[0]) && !/does not support/.test(hu[1]), 'unknown help, FR and EN');
  const tOf = (c) => (k, o = {}) => k.split('.').reduce((x, y) => (x == null ? x : x[y]), c) ?? o.defaultValue ?? k;
  const has = (c) => (k) => k.split('.').reduce((x, y) => (x == null ? x : x[y]), c) != null;
  const shown = (c, code) => convertErrorText(tOf(c), has(c), { code });
  assert(shown(fr, 'gloss_unverified') === fr.convert.error_gloss_unverified
    && shown(en, 'gloss_unverified') === en.convert.error_gloss_unverified
    && /n'a pas répondu/.test(shown(fr, 'gloss_unverified')) && !/ne supporte pas/.test(shown(fr, 'gloss_unverified'))
    && !/does not support/.test(shown(en, 'gloss_unverified')), 'conversion refused as unverified, FR and EN');
  assert(shown(fr, 'gloss_not_supported') === fr.convert.error_gloss_not_supported
    && shown(en, 'gloss_not_supported') === en.convert.error_gloss_not_supported,
    'a confirmed incompatibility is said as before');
}

console.log(`\n${pass} passed, ${fail} failed`);
process.exit(fail ? 1 : 0);
