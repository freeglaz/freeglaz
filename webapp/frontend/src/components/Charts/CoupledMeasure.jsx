// Print and measure (coupled measurement): the check before the session and the view of a
// running session. The server checks everything (GET …/print-and-measure/preflight) and stays
// the authority at the go; these views only show what it says.
import { useEffect, useState } from 'react';
import { createPortal } from 'react-dom';
import i18n from '../../i18n';
import { AlertTriangle, CheckCircle2, Info, Printer, ScanLine, XCircle } from 'lucide-react';
import * as api from '../../api/client.js';
import ConfirmModal from '../ui/ConfirmModal.jsx';
import { errorText } from '../../lib/errorText.js';
import { tint } from '../../lib/tint.js';
import { STEPS, durationParts, parseStabMinutes, stepOf, outcomeOf, warningText } from '../../lib/coupledMeasure.js';
import { Z9RestartPanel } from '../Z9Restart/Z9Restart.jsx';

function durationText(t, seconds) {
  const { h, m } = durationParts(seconds);
  return h ? t('coupled.dialog.duration_hm', { h, m: String(m).padStart(2, '0') }) : t('coupled.dialog.duration_m', { m });
}

/** The check before a session: stabilisation, refusals, warnings, paper and duration. The go
 *  sends the warnings shown (accepted by starting). Mounted while open. */
export function CoupledMeasureDialog({ t, chart, paperName, initialMinutes = 0, busy = false, notice = null,
                                       recheck = 0, onConfirm, onCancel }) {
  const [text, setText] = useState(String(initialMinutes));
  const minutes = parseStabMinutes(text);
  // The check follows the minutes typed (debounced) and is read again on request (recheck);
  // only the answer to the current request shows, the dialog reads "checking" until it comes.
  const key = minutes == null || !chart?.chart_id ? null : `${chart.chart_id}|${minutes}|${recheck}`;
  const [answer, setAnswer] = useState({ key: null, data: null, error: null });

  useEffect(() => {
    if (key == null) return undefined;
    let live = true;
    const id = setTimeout(() => {
      api.getPrintAndMeasureCheck(chart.chart_id, { colorStabMinutes: minutes })
        .then((data) => { if (live) setAnswer({ key, data, error: null }); })
        .catch((e) => { if (live) setAnswer({ key, data: null, error: errorText(e, t) }); });
    }, 350);
    return () => { live = false; clearTimeout(id); };
  }, [key, chart?.chart_id, minutes, t]);

  useEffect(() => {
    const h = (e) => { if (e.key === 'Escape' && !busy) { e.preventDefault(); onCancel?.(); } };
    window.addEventListener('keydown', h);
    return () => window.removeEventListener('keydown', h);
  }, [busy, onCancel]);

  const current = key != null && answer.key === key;
  const check = { loading: key != null && !current, data: current ? answer.data : null, error: current ? answer.error : null };
  const data = check.data;
  const refusals = data?.refusals || [];
  const warnings = data?.warnings || [];
  const canGo = !busy && !check.loading && !check.error && minutes != null && data?.ok === true;

  return createPortal(
    // above the profile wizard (z-[100]), like its own dialogs
    <div className="fixed inset-0 z-[110] flex items-center justify-center bg-black/50" role="dialog" aria-modal="true"
         onClick={() => { if (!busy) onCancel?.(); }} data-testid="coupled-dialog">
      <div className="bg-surface border border-border-soft rounded-xl shadow-xl p-5 w-[540px] max-w-[92vw] max-h-[88vh] overflow-y-auto space-y-3"
           onClick={(e) => e.stopPropagation()}>
        <div className="flex items-center gap-2">
          <Printer size={18} className="text-accent"/><ScanLine size={18} className="text-accent"/>
          <h2 className="text-base font-semibold text-text-strong tracking-tight">{t('coupled.dialog.title')}</h2>
        </div>
        <p className="text-sm text-text-muted leading-relaxed">
          {t('coupled.dialog.intro', { chart: chart?.chart_id, paper: paperName })}
        </p>

        <label className="block space-y-1">
          <span className="text-xs2 font-medium text-text-strong">{t('coupled.dialog.stab_label')}</span>
          <input type="text" inputMode="numeric" value={text} onChange={(e) => setText(e.target.value)} disabled={busy}
                 data-testid="coupled-stab" aria-invalid={minutes == null}
                 className="block w-28 text-sm bg-sunken text-text-strong rounded px-2 py-1 border border-border-soft"/>
          <span className="block text-tiny text-text-faint leading-snug">{t('coupled.dialog.stab_hint')}</span>
          {minutes == null && <span className="block text-tiny text-warn">{t('coupled.dialog.stab_invalid')}</span>}
        </label>

        {notice && (
          <div className="flex items-start gap-2 text-tiny text-warn rounded-md px-3 py-2 leading-snug" style={tint('--warn', 14)}>
            <AlertTriangle size={14} className="flex-shrink-0 mt-0.5"/><span>{notice}</span>
          </div>
        )}
        {check.loading && <p className="text-tiny text-text-faint">{t('coupled.dialog.checking')}</p>}
        {check.error && (
          <div className="flex items-start gap-2 text-tiny text-danger rounded-md px-3 py-2 leading-snug" style={tint('--danger', 10)}>
            <XCircle size={14} className="flex-shrink-0 mt-0.5"/>
            <span>{t('coupled.dialog.check_failed', { error: check.error })}</span>
          </div>
        )}
        {!check.loading && refusals.length > 0 && (
          <div className="space-y-1" data-testid="coupled-refusals">
            <div className="text-tiny font-semibold uppercase tracking-wide text-danger">{t('coupled.dialog.refusals_title')}</div>
            <ul className="space-y-1">
              {refusals.map((r) => (
                <li key={r.code} data-refusal={r.code} className="flex items-start gap-2 text-xs2 text-text-strong">
                  <XCircle size={14} className="flex-shrink-0 mt-0.5 text-danger"/>
                  <span>
                    {t(`coupled.refusal.${r.code}`, { defaultValue: r.text || r.code })}
                    {r.code === 'page_not_conform' && r.text && (
                      <span className="block text-tiny text-text-faint font-mono break-words">{r.text}</span>
                    )}
                  </span>
                </li>
              ))}
            </ul>
          </div>
        )}
        {!check.loading && refusals.length === 0 && warnings.length > 0 && (
          <div className="space-y-1" data-testid="coupled-warnings">
            <div className="text-tiny font-semibold uppercase tracking-wide text-warn">{t('coupled.dialog.warnings_title')}</div>
            <ul className="space-y-1">
              {warnings.map((w) => (
                <li key={w.code} data-warning={w.code} className="flex items-start gap-2 text-xs2 text-text-strong leading-snug">
                  <AlertTriangle size={14} className="flex-shrink-0 mt-0.5 text-warn"/><span>{warningText(t, w)}</span>
                </li>
              ))}
            </ul>
            <p className="text-tiny text-text-muted">{t('coupled.dialog.accept_note')}</p>
          </div>
        )}
        {!check.loading && data?.info?.paper_length_mm != null && (
          <div className="text-xs2 text-text-muted space-y-0.5 bg-sunken rounded-md px-3 py-2">
            <div>{t('coupled.dialog.length', { m: (data.info.paper_length_mm / 1000).toLocaleString(i18n.language || 'en', { maximumFractionDigits: 2 }) })}</div>
            {data.info.estimated_s != null && <div>{t('coupled.dialog.duration', { d: durationText(t, data.info.estimated_s) })}</div>}
            {data.quality && <div>{t('coupled.dialog.quality', { q: data.quality })}</div>}
          </div>
        )}

        <div className="flex gap-2 justify-end pt-1">
          <button type="button" onClick={onCancel} disabled={busy}
                  className="px-3.5 py-2 rounded-md text-sm font-medium text-text-strong bg-sunken hover:bg-sunken-deep disabled:opacity-50">
            {t('common.cancel')}
          </button>
          <button type="button" disabled={!canGo} data-action="coupled-go"
                  onClick={() => onConfirm?.({ minutes, warnings: warnings.map((w) => w.code) })}
                  className="px-3.5 py-2 rounded-md text-sm font-semibold bg-accent hover:bg-accent-press text-on-accent disabled:opacity-50">
            {t('coupled.dialog.confirm')}
          </button>
        </div>
      </div>
    </div>, document.body);
}

/** A running session: its steps, the current one marked; "Stop following" asks first. */
export function CoupledProgressView({ t, job, stabMinutes = 0, onStop }) {
  const [askStop, setAskStop] = useState(false);
  const [stopping, setStopping] = useState(false);
  const current = stepOf(job);
  const at = STEPS.indexOf(current);
  const label = (s) => (s === 'before_measure' && stabMinutes > 0
    ? t('coupled.step.before_measure_stab', { n: stabMinutes }) : t(`coupled.step.${s}`));
  return (
    <div className="space-y-3 py-2" data-testid="coupled-progress" data-step={current}>
      <div className="flex items-center gap-2 text-text-strong">
        <ScanLine size={16} className="text-accent animate-pulse"/>
        <span className="font-medium">{t('coupled.progress.title')}</span>
      </div>
      <ol className="space-y-1">
        {STEPS.map((s, i) => (
          <li key={s} data-step-item={s}
              className={`flex items-center gap-2 text-xs2 ${i < at ? 'text-text-muted' : i === at ? 'text-text-strong font-semibold' : 'text-text-faint'}`}>
            {i < at ? <CheckCircle2 size={13} className="text-ok"/>
              : <span className={`w-3 h-3 rounded-full border-2 ${i === at ? 'border-accent bg-accent-soft' : 'border-border-strong'}`}/>}
            {label(s)}
          </li>
        ))}
      </ol>
      <div className="w-full h-2 rounded-full bg-sunken overflow-hidden">
        <div className="h-full bg-accent transition-all" style={{ width: `${job?.percent || 2}%` }}/>
      </div>
      <p className="text-tiny text-text-faint leading-relaxed">{t('coupled.progress.hint')}</p>
      <div className="flex justify-end">
        <button type="button" onClick={() => setAskStop(true)} disabled={stopping} data-action="coupled-stop"
                className="text-xs2 font-medium border border-border-soft text-text-muted px-3 py-1.5 rounded-md hover:text-text-strong hover:bg-sunken disabled:opacity-50">
          {stopping ? t('coupled.progress.stopping') : t('coupled.progress.stop_btn')}
        </button>
      </div>
      <ConfirmModal open={askStop} title={t('coupled.progress.stop_title')} message={t('coupled.progress.stop_message')}
        icon={<AlertTriangle size={18} className="text-warn"/>}
        confirmLabel={t('coupled.progress.stop_btn')} cancelLabel={t('common.cancel')} confirmKind="danger"
        onCancel={() => setAskStop(false)}
        onConfirm={() => { setAskStop(false); setStopping(true); Promise.resolve(onStop?.()).finally(() => setStopping(false)); }}/>
    </div>
  );
}

/** How the session ended: its title, what happened, and what to do now. */
export function CoupledOutcome({ t, job }) {
  const o = outcomeOf(job);
  if (!o) return null;
  // the server's own words (English, technical) apart, after the sentences
  const detail = o.result === 'measured' ? job.print_record_error : job.error;
  const tone = o.tone === 'ok' ? 'text-ok' : o.tone === 'warn' ? 'text-warn' : 'text-danger';
  const bg = tint(o.tone === 'ok' ? '--ok' : o.tone === 'warn' ? '--warn' : '--danger', o.tone === 'ok' ? 10 : 14);
  const Icon = o.tone === 'ok' ? CheckCircle2 : o.tone === 'warn' ? AlertTriangle : XCircle;
  const lines = [];
  if (o.result === 'measured') {
    lines.push(t('coupled.result.measured', { n: job.n_patches ?? '—' }));
    if (o.doubtful) lines.push(t('coupled.result.doubtful'));
    if (job.print_record_error) lines.push(t('coupled.result.print_record_error'));
  } else {
    lines.push(t(`coupled.result.${o.result}`));
    if (o.printed) lines.push(t('coupled.result.printed_note'));
  }
  if (o.rest && ['silent', 'error', 'timeout'].includes(o.rest)) lines.push(t(`coupled.result.rest_${o.rest}`));
  // printed with the cutter off: the chart stays on the roll (both models)
  if (o.printed) lines.push(t('coupled.result.cut_note'));
  return (
    <div className="space-y-2.5">
      <div className={`rounded-md px-3 py-2.5 space-y-1.5 ${tone}`} style={bg} data-testid="coupled-outcome" data-result={o.result}>
        <div className="flex items-center gap-2 font-semibold text-sm">
          <Icon size={16}/>{t(`coupled.result.${o.result}_title`)}
        </div>
        {lines.map((l) => <p key={l} className="text-xs2 text-text-strong leading-snug flex items-start gap-1.5"><Info size={12} className="mt-0.5 flex-shrink-0 opacity-60"/>{l}</p>)}
        {detail && <p className="text-tiny text-text-muted leading-snug break-words pl-[18px]" data-outcome-detail>{t('coupled.result.detail', { error: detail })}</p>}
      </div>
      {/* on a Z9, the restart the server advises after the session (shown only then) */}
      <Z9RestartPanel/>
    </div>
  );
}
