/**
 * Messages of the print preview (PrintPreview.messages, note 198), for both print paths.
 *
 * The backend sends each message with a code, a level and parameters; the interface
 * translates the code and formats the parameters for the language. Where each level goes:
 * - error   : the preview's red box; printing is refused;
 * - warning : the preview's warning box, once, with the consequence and the action;
 * - info    : a discreet line under the preview;
 * - technical: the technical details only.
 * An unknown code is never dropped: a generic translated sentence, with the English text.
 */
import { formatBytes, formatDuration } from './pcl3guiParams.js';

export const LEVELS = ['error', 'warning', 'info', 'technical'];

/** The messages of one level (empty for a preview without them). */
export function messagesOf(preview, level) {
  return (preview?.messages || []).filter((m) => m?.level === level);
}

function num(lang, digits) {
  return new Intl.NumberFormat(lang, { maximumFractionDigits: digits, useGrouping: false });
}

/** The parameters of a message, formatted for ``lang``: lengths in mm with one decimal,
 * resolutions without grouping, bytes and durations in their units. */
export function formatParams(params, lang) {
  const out = {};
  for (const [k, v] of Object.entries(params || {})) {
    if (typeof v !== 'number') { out[k] = v; continue; }
    if (k.endsWith('_mm')) out[k] = num(lang, 1).format(v);
    else if (k.endsWith('_bytes')) out[k] = formatBytes(v, lang);
    else if (k === 'seconds') out[k] = formatDuration(v, lang);
    else out[k] = num(lang, 2).format(v);
  }
  return out;
}

/**
 * The translated sentence of a message. ``exists(key)`` says whether a translation exists
 * (i18n.exists); ``variant`` picks a variant of the sentence (``icc_mismatch`` names the
 * Convert tab only when it is shown).
 */
export function messageText(t, exists, m, lang, { convertTab = false } = {}) {
  const params = formatParams(m.params, lang);
  if (m.params?.axis) params.axis = t(`preview_msg.axis_${m.params.axis}`, { defaultValue: m.params.axis });
  if (m.params?.method) {
    params.method_label = t(`print.advanced_quantization_${m.params.method}`, { defaultValue: m.params.method });
  }
  let key = `preview_msg.${m.code}`;
  if (m.code === 'icc_mismatch' && convertTab) key = 'preview_msg.icc_mismatch_convert';
  if (exists(key)) return t(key, params);
  const generic = m.level === 'error' ? 'preview_msg.unknown_error' : 'preview_msg.unknown_other';
  return t(generic, { detail: m.text });
}

/** Errors, warnings and infos of a preview, translated, for the preview's boxes. */
export function previewTexts(t, exists, preview, lang, opts) {
  const tr = (level) => messagesOf(preview, level).map((m) => ({
    code: m.code, text: messageText(t, exists, m, lang, opts),
  }));
  return { errors: tr('error'), warnings: tr('warning'), infos: tr('info') };
}
