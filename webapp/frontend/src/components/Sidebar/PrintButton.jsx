import { useEffect, useState } from 'react';
import { useTranslation } from 'react-i18next';
import { UIState, isPrintable } from '../../lib/state-machine.js';
import { fmtPct } from '../../lib/format.js';
import { stepKey, formatElapsed } from '../../lib/printProgress.js';

/** Seconds since `startedAt`, ticking while `active`. */
function useElapsed(startedAt, active) {
  const [now, setNow] = useState(() => Date.now());
  useEffect(() => {
    if (!active) return undefined;
    setNow(Date.now());
    const id = setInterval(() => setNow(Date.now()), 1000);
    return () => clearInterval(id);
  }, [active, startedAt]);
  return startedAt ? (now - startedAt) / 1000 : 0;
}

/**
 * Primary button + variants:
 *   - F_mismatch → printable; the profile difference is said once, by the preview's
 *     warning (note 198), and its state is on the paper card
 *   - E_printing → the step + its measured percentage, or the elapsed time when the step
 *     measures nothing (note 198) + Cancel button
 *   - C_oversized → disabled, label "Print · image too large"
 *   - C_blocked → disabled, label "Cannot print" (the reasons are on the preview)
 *   - otherwise → solid HP Blue button or disabled neutral gray
 */
export default function PrintButton({ state, printJob = null, geomStale = false, onPrint, onCancel }) {
  const { t } = useTranslation();
  const printing = state === UIState.E_PRINTING;
  const fraction = printJob?.fraction ?? null;
  const elapsed = useElapsed(printJob?.startedAt ?? null, printing);
  // geomStale = the geometry/overflow guard has not been re-evaluated for the
  // current paper+orientation yet (e.g. just after a paper change). Safe by
  // default: no print on unrevalidated geometry (Bug A) — the button re-enables
  // as soon as the fresh preview arrives.
  const printable = isPrintable(state) && !geomStale;

  return (
    <div className="px-5 pt-3.5 pb-4 border-t border-border-soft">
      {printing ? (
        <>
          <div className="flex justify-between mb-2 text-xs" data-testid="print-progress"
               data-step={printJob?.step || 'init'} data-measured={fraction != null ? 'yes' : 'no'}>
            <span className="text-text-strong font-medium">{t(stepKey(printJob?.step))}</span>
            <span className="text-text-muted font-mono tabular-nums">
              {fraction != null ? fmtPct(fraction * 100) : formatElapsed(elapsed)}
            </span>
          </div>
          <div className="h-1.5 bg-sunken rounded-full overflow-hidden">
            {fraction != null ? (
              <div key="measured" className="h-full bg-accent rounded-full transition-[width] duration-300" style={{ width: `${fraction * 100}%` }}/>
            ) : (
              // Nothing measured in this step: an activity bar, never a made-up amount.
              <div key="activity" className="h-full w-full bg-accent opacity-60 rounded-full animate-pulse"/>
            )}
          </div>
          <button
            type="button"
            onClick={onCancel}
            className="w-full mt-3 py-2 bg-transparent border border-border-soft rounded-md text-sm2 font-medium text-text-muted hover:text-text-strong hover:bg-surface transition-colors">
            {t('common.cancel')}
          </button>
        </>
      ) : (
        <button
          type="button"
          disabled={!printable}
          onClick={onPrint}
          className={`w-full py-3 rounded-lg text-sm font-semibold tracking-tight transition-colors
            ${printable
              ? 'bg-accent hover:bg-accent-press text-on-accent shadow-sm cursor-pointer'
              : 'bg-sunken-deep text-text-faint cursor-not-allowed'}`}>
          {state === UIState.C_OVERSIZED ? t('print.action_print_oversized')
            : state === UIState.C_BLOCKED ? t('print.action_print_blocked')
            : t('print.action_print')}
        </button>
      )}
    </div>
  );
}
