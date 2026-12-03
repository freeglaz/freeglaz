import { Check, Circle, Loader2 } from 'lucide-react';
import { useTranslation } from 'react-i18next';
import { fmtPct } from '../../lib/format.js';
import { formatElapsed } from '../../lib/printProgress.js';
import { convertStepRows } from '../../lib/convertJob.js';

/**
 * A conversion in progress (note 198, P7): its steps, the current one with a percentage
 * only when measured (the link table), otherwise an activity bar; the elapsed time; and
 * Cancel. "Cancelling" until the backend says it has stopped.
 */
export default function ConvertProgress({ job, onCancel }) {
  const { t } = useTranslation();
  const rows = convertStepRows(job);
  const cancelling = job?.status === 'cancelling';
  const fraction = job?.fraction ?? null;
  return (
    <div data-testid="convert-progress" data-step={job?.step || ''} data-status={job?.status || ''}
         data-measured={fraction != null ? 'yes' : 'no'}>
      <ol className="space-y-1 mb-2.5">
        {rows.map((r) => (
          <li key={r.step} data-state={r.state}
              className={`flex items-center gap-2 text-xs2 ${r.state === 'pending' ? 'text-text-faint' : 'text-text-strong'}`}>
            {r.state === 'done' && <Check size={12} className="text-icc-ok flex-shrink-0" aria-hidden="true"/>}
            {r.state === 'current' && <Loader2 size={12} className="animate-spin text-accent flex-shrink-0" aria-hidden="true"/>}
            {r.state === 'pending' && <Circle size={10} className="flex-shrink-0 mx-px" aria-hidden="true"/>}
            <span className="flex-1">{t(`convert.step_${r.step}`)}</span>
            {r.state === 'current' && fraction != null && (
              <span className="font-mono tabular-nums text-text-muted">{fmtPct(fraction * 100)}</span>
            )}
          </li>
        ))}
      </ol>
      <div className="h-1.5 bg-sunken rounded-full overflow-hidden">
        {fraction != null ? (
          <div key="measured" className="h-full bg-accent rounded-full transition-[width] duration-300" style={{ width: `${fraction * 100}%` }}/>
        ) : (
          <div key="activity" className="h-full w-full bg-accent opacity-60 rounded-full animate-pulse"/>
        )}
      </div>
      <div className="flex items-center justify-between mt-2.5">
        <span className="text-xs2 text-text-muted font-mono tabular-nums">
          {cancelling ? t('convert.cancelling') : t('convert.elapsed', { time: formatElapsed(job?.elapsed_s) })}
        </span>
        <button type="button" onClick={onCancel} disabled={cancelling}
                className="px-3 py-1.5 bg-transparent border border-border-soft rounded-md text-xs2 font-medium text-text-muted hover:text-text-strong hover:bg-surface transition-colors disabled:opacity-40">
          {t('common.cancel')}
        </button>
      </div>
    </div>
  );
}
