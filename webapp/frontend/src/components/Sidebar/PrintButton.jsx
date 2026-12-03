import { useTranslation } from 'react-i18next';
import { UIState, isPrintable } from '../../lib/state-machine.js';
import { fmtPct } from '../../lib/format.js';

/**
 * Primary button + variants:
 *   - F_mismatch → printable; the profile difference is said once, by the preview's
 *     warning (note 198), and its state is on the paper card
 *   - E_printing → label + progress + Cancel button
 *   - C_oversized → disabled, label "Print · image too large"
 *   - C_blocked → disabled, label "Cannot print" (the reasons are on the preview)
 *   - otherwise → solid HP Blue button or disabled neutral gray
 */
export default function PrintButton({ state, progress = 0, geomStale = false, onPrint, onCancel }) {
  const { t } = useTranslation();
  const printing = state === UIState.E_PRINTING;
  // geomStale = the geometry/overflow guard has not been re-evaluated for the
  // current paper+orientation yet (e.g. just after a paper change). Safe by
  // default: no print on unrevalidated geometry (Bug A) — the button re-enables
  // as soon as the fresh preview arrives.
  const printable = isPrintable(state) && !geomStale;
  const pctNum = Math.round(progress * 100);

  return (
    <div className="px-5 pt-3.5 pb-4 border-t border-border-soft">
      {printing ? (
        <>
          <div className="flex justify-between mb-2 text-xs">
            <span className="text-text-strong font-medium">{t('print.sending_to_z9')}</span>
            <span className="text-text-muted font-mono tabular-nums">{fmtPct(pctNum)}</span>
          </div>
          <div className="h-1.5 bg-sunken rounded-full overflow-hidden">
            <div className="h-full bg-accent rounded-full transition-[width] duration-300" style={{ width: `${pctNum}%` }}/>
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
