// Restart advised on a DesignJet Z9 after a SOL print: the panel (explanation, remote restart,
// "I restarted it") and a non-blocking banner that opens it. A firmware defect of the Z9: after
// a print in a SOL session, the next job stops on a printer error until the printer restarts.
// Nothing is blocked; the server checks everything (rest, freeglaz idle, password).
import { useState } from 'react';
import { createPortal } from 'react-dom';
import { useTranslation } from 'react-i18next';
import { AlertTriangle, CheckCircle2, Power, RotateCw, XCircle } from 'lucide-react';
import { useZ9Restart } from '../../hooks/useZ9Restart.js';
import { bannerShown, panelDone, panelShown, refusalKey, restartLine, restartRunning } from '../../lib/z9Restart.js';
import { tint } from '../../lib/tint.js';

/** The panel: shown while a restart is advised, runs, or has just ended. */
export function Z9RestartPanel({ z9 }) {
  const { t } = useTranslation();
  const own = useZ9Restart({ enabled: !z9 });
  const { info, acting, actionError, restart, markRestarted } = z9 || own;
  if (!panelShown(info)) return null;
  const running = restartRunning(info);
  const last = info.restart;
  const line = restartLine(last);
  const refusal = refusalKey(actionError);
  const done = panelDone(info);
  return (
    <div className={`rounded-md border px-3 py-2.5 space-y-2 ${done ? 'border-ok' : 'border-warn'}`}
         style={tint(done ? '--ok' : '--warn', done ? 9 : 12)} data-testid="z9-restart-panel"
         data-advised={info.advised ? '1' : '0'} data-restart={last?.state || ''}>
      <div className="flex items-center gap-2 text-sm font-semibold text-text-strong">
        {done ? <CheckCircle2 size={16} className="text-ok"/> : <Power size={16} className="text-warn"/>}
        {done ? t('z9_restart.done_title') : t('z9_restart.title')}
      </div>
      {!done && (
        <>
          <p className="text-xs2 text-text-strong leading-snug">{t('z9_restart.why')}</p>
          <p className="text-xs2 text-text-strong leading-snug">{t('z9_restart.cut_first')}</p>
        </>
      )}
      {line && <p className="text-xs2 text-text-muted leading-snug" data-restart-line>{t(line.key, line.values)}</p>}
      {actionError && (
        <p className="flex items-start gap-1.5 text-xs2 text-danger leading-snug">
          <XCircle size={13} className="mt-0.5 flex-shrink-0"/>{refusal ? t(refusal, { defaultValue: actionError.message }) : actionError.message}
        </p>
      )}
      {info.advised && !info.admin_password && (
        <p className="text-tiny text-text-muted leading-snug">{t('z9_restart.no_password')}</p>
      )}
      {info.advised && (
        <div className="flex flex-wrap items-center justify-end gap-2 pt-0.5">
          <button type="button" onClick={markRestarted} disabled={acting || running} data-action="z9-restarted"
                  className="text-xs2 font-medium border border-border-soft text-text-muted px-3 py-1.5 rounded-md hover:text-text-strong hover:bg-sunken disabled:opacity-50">
            {t('z9_restart.i_restarted')}
          </button>
          <button type="button" onClick={restart} disabled={acting || running || !info.admin_password} data-action="z9-restart"
                  className="flex items-center gap-1.5 text-xs2 font-semibold bg-accent text-on-accent px-3 py-1.5 rounded-md hover:bg-accent-press disabled:opacity-50">
            <RotateCw size={13} className={running ? 'animate-spin' : ''}/>
            {running ? t('z9_restart.restarting_btn') : t('z9_restart.restart_btn')}
          </button>
        </div>
      )}
    </div>
  );
}

/** A non-blocking banner while a restart is advised (or runs); it opens the panel. */
export function Z9RestartBanner({ className = '' }) {
  const { t } = useTranslation();
  const z9 = useZ9Restart();
  const [open, setOpen] = useState(false);
  const info = z9.info;
  const shown = bannerShown(info);
  // the panel stays open after the advice clears, to show how a restart launched there ended;
  // with nothing left to show ("I restarted it"), it closes
  const dialog = open && panelShown(info);
  if (!shown && !dialog) return null;
  return (
    <>
      {shown && <div className={`flex items-start gap-2 rounded-md border border-warn px-3 py-2 text-xs2 text-text-strong leading-snug ${className}`}
           style={tint('--warn', 12)} data-testid="z9-restart-banner">
        <AlertTriangle size={14} className="text-warn flex-shrink-0 mt-0.5"/>
        <span className="flex-1">{restartRunning(info) ? t('z9_restart.banner_running') : t('z9_restart.banner')}</span>
        <button type="button" onClick={() => setOpen(true)} data-action="z9-restart-open"
                className="text-xs2 font-semibold text-accent hover:underline flex-shrink-0">{t('z9_restart.banner_open')}</button>
      </div>}
      {dialog && createPortal(
        // above the profile wizard (z-[100]) too, where the banner also shows
        <div className="fixed inset-0 z-[110] flex items-center justify-center bg-black/50" role="dialog" aria-modal="true"
             onClick={() => setOpen(false)}>
          <div className="bg-surface border border-border-soft rounded-xl shadow-xl p-5 w-[480px] max-w-[92vw] space-y-3"
               onClick={(e) => e.stopPropagation()}>
            <Z9RestartPanel z9={z9}/>
            <div className="flex justify-end">
              <button type="button" onClick={() => setOpen(false)}
                      className="px-3.5 py-2 rounded-md text-sm font-medium text-text-strong bg-sunken hover:bg-sunken-deep">
                {t('common.close')}
              </button>
            </div>
          </div>
        </div>, document.body)}
    </>
  );
}
