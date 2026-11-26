import { useTranslation } from 'react-i18next';
import { chartLocator } from '../../lib/externalSession.js';

// The printed chart in miniature, as its generator laid it out (every position is the
// generator's, in mm from the chart's top-left): each strip at its place, coloured like the
// strip map, the strip chartread asks for outlined. With pages side by side across the roll,
// each column is outlined and numbered, so the user finds the strip on the paper. Presentational
// only; solid theme colours (CSS variables), no opacity modifiers.
const FILL = {
  saved: 'var(--success)',
  acquired: 'var(--warn)',
  current: 'var(--accent)',
  pending: 'var(--border-soft)',
};

export default function ChartLocator({ snap }) {
  const { t } = useTranslation();
  const loc = chartLocator(snap);
  if (!loc) return null;
  const current = loc.strips.find((s) => s.status === 'current');
  const pad = Math.max(loc.w, loc.h) * 0.01;
  return (
    <div data-chart-locator={loc.columns} data-current-column={current?.column ?? ''}>
      <div className="text-[10px] font-semibold uppercase tracking-[0.06em] text-text-muted mb-1">
        {t('external_measure.read.locator')}
      </div>
      <svg viewBox={`${-pad} ${-pad} ${loc.w + 2 * pad} ${loc.h + 2 * pad}`} role="img"
           aria-label={current ? t('external_measure.read.locator_current', { pass: current.label, column: current.column })
             : t('external_measure.read.locator')}
           className="w-full max-h-[150px] rounded-sm border border-border-soft" style={{ background: 'var(--bg)' }}
           preserveAspectRatio="xMidYMid meet">
        {loc.strips.map((s) => (
          <rect key={s.label} data-locator-strip={s.label} data-status={s.status}
                x={s.x[0]} y={s.y[0]} width={Math.max(0.1, s.x[1] - s.x[0])} height={Math.max(0.1, s.y[1] - s.y[0])}
                fill={FILL[s.status] || FILL.pending}
                stroke={s.status === 'current' ? 'var(--text-strong)' : 'none'}
                strokeWidth={s.status === 'current' ? pad * 0.6 : 0}/>
        ))}
        {loc.columns > 1 && loc.columnList.map((c) => (
          <g key={`c${c.column}-${c.row}`} data-locator-column={c.column}>
            <rect x={c.x_mm} y={0} width={c.w_mm} height={loc.h} fill="none"
                  stroke="var(--text-muted)" strokeWidth={pad * 0.3} strokeDasharray={`${pad * 2} ${pad}`}/>
            <text x={c.x_mm + pad} y={loc.h - pad} fontSize={Math.min(loc.h * 0.12, c.w_mm * 0.06)}
                  fill="var(--text-muted)">{t('external_measure.read.column_short', { column: c.column })}</text>
          </g>
        ))}
      </svg>
    </div>
  );
}
