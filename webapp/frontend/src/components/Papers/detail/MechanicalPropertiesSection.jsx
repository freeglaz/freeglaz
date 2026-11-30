import { useEffect, useState } from 'react';
import { Settings2 } from 'lucide-react';
import { useTranslation } from 'react-i18next';
import * as api from '../../../api/client.js';
import { FIELD_LABEL_KEYS, apiErrorText, mechanicalState, missingFields } from '../../../lib/mechanicalProperties.js';

const DRY_LABELS = { 0: 'dry_time_0', 50: 'dry_time_50', 100: 'dry_time_100', 150: 'dry_time_150' };
const WHEEL_LABELS = { LOW: 'star_wheels_LOW', INTERMEDIATE: 'star_wheels_INTERMEDIATE', HIGH: 'star_wheels_HIGH' };
const RIB_LABELS = { LOW: 'pen_to_rib_LOW', HIGH: 'pen_to_rib_HIGH' };

// Z9 only (lib/mechanicalProperties.js): on another model the four Z9 fields are never shown,
// and a value the printer did not report is shown as missing, never as a default.
export default function MechanicalPropertiesSection({ paper, onModify }) {
  const { t } = useTranslation();
  // Result of the read, tagged with the paper it was made for: until the read of the
  // current paper answers, the section is "loading" (never the previous paper's values).
  const [result, setResult] = useState({ paper: null, data: null, error: null });

  useEffect(() => {
    if (!paper?.mediaid) return;
    let cancelled = false;
    api.getMechanicalProperties(paper.mediaid)
      .then((data) => { if (!cancelled) setResult({ paper, data, error: null }); })
      .catch((e) => {
        if (!cancelled) setResult({ paper, data: null, error: apiErrorText(e.detail, e.status) || e.message });
      });
    return () => { cancelled = true; };
  }, [paper]);

  const current = result.paper === paper;
  const props = current ? result.data : null;
  const error = current ? result.error : null;
  const state = mechanicalState({ data: props, error, loading: !current });
  const canModify = paper?.custom && onModify && (state === 'ready' || state === 'incomplete');
  const missing = props ? missingFields(props) : [];
  const shown = (v) => (v === null || v === undefined ? t('papers.mech.missing_value') : null);

  return (
    <section className="px-5 py-4 border-b border-border-soft">
      <div className="flex items-center justify-between mb-3">
        <h3 className="text-[11px] font-semibold tracking-[0.08em] uppercase text-text-muted">
          {t('papers.mech.title')}
        </h3>
        {canModify && (
          <button
            type="button"
            onClick={() => onModify(paper)}
            title={t('papers.mech.modify')}
            className="flex items-center gap-1.5 px-2 py-1 rounded text-tiny font-medium text-text-muted hover:text-text-strong hover:bg-sunken transition-colors">
            <Settings2 size={11} strokeWidth={2} aria-hidden="true"/>
            {t('papers.mech.modify')}
          </button>
        )}
      </div>
      {state === 'unsupported' && (
        <div className="text-[11.5px] text-text-muted">{t('papers.mech.unsupported_model')}</div>
      )}
      {state === 'error' && (
        <div role="alert" className="text-[11.5px] text-danger">{t('papers.mech.load_error', { message: error })}</div>
      )}
      {state === 'loading' && (
        <div className="text-[11px] text-text-faint italic">{t('papers.mech.placeholder')}</div>
      )}
      {(state === 'ready' || state === 'incomplete') && (
        <>
          <div className="bg-surface border border-border-soft rounded-lg p-3.5 space-y-2">
            <Row label={t('modify_mechanical.pen_to_rib_label')}
                 value={shown(props.pen_to_rib) ?? t(`modify_mechanical.${RIB_LABELS[props.pen_to_rib]}`)}
                 raw={props.pen_to_rib ?? '—'}/>
            <Row label={t('modify_mechanical.dry_time_label')}
                 value={shown(props.dry_time_factor)
                   ?? (DRY_LABELS[props.dry_time_factor]
                     ? `${t(`modify_mechanical.${DRY_LABELS[props.dry_time_factor]}`)} ${props.dry_time_factor}%`
                     : `${props.dry_time_factor}%`)}
                 raw={props.dry_time_factor == null ? '—' : `${props.dry_time_factor}%`}/>
            <Row label={t('modify_mechanical.star_wheels_label')}
                 value={shown(props.star_wheel_pos) ?? t(`modify_mechanical.${WHEEL_LABELS[props.star_wheel_pos]}`)}
                 raw={props.star_wheel_pos ?? '—'}/>
            <Row label={t('modify_mechanical.cutter_label')}
                 value={shown(props.cutter) ?? t(props.cutter ? 'modify_mechanical.cutter_true' : 'modify_mechanical.cutter_false')}
                 raw={props.cutter == null ? '—' : (props.cutter ? '1' : '0')}/>
          </div>
          {state === 'incomplete' && (
            <div className="mt-2 text-[11px] text-text-muted">
              {t('papers.mech.incomplete', { fields: missing.map((f) => t(FIELD_LABEL_KEYS[f])).join(', ') })}
            </div>
          )}
        </>
      )}
    </section>
  );
}

function Row({ label, value, raw }) {
  return (
    <div className="flex items-baseline justify-between gap-3">
      <span className="text-[11.5px] text-text-muted">{label}</span>
      <div className="flex items-baseline gap-2">
        <span className="text-[11.5px] text-text-strong font-medium">{value}</span>
        <span className="text-[10px] font-mono text-text-faint">{raw}</span>
      </div>
    </div>
  );
}
