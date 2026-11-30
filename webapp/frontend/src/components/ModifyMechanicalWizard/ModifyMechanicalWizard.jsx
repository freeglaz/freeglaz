import { useCallback, useEffect, useState } from 'react';
import { RotateCcw } from 'lucide-react';
import { useTranslation } from 'react-i18next';
import * as api from '../../api/client.js';
import Modal from '../wizards/shared/Modal.jsx';
import ModalHeader from '../wizards/shared/ModalHeader.jsx';
import Stepper from '../wizards/shared/Stepper.jsx';
import WizButtonBar from '../wizards/shared/ButtonBar.jsx';
import Banner from '../wizards/shared/Banner.jsx';
import StepHero from '../wizards/shared/StepHero.jsx';
import { Picto } from '../wizards/shared/Pictograms.jsx';
import Segmented from '../wizards/shared/controls/Segmented.jsx';
import Field from '../wizards/shared/controls/Field.jsx';
import {
  EMPTY_FORM, FIELD_LABEL_KEYS, apiErrorText, buildApplyBody, buildRestoreBody, canApply, dryTimeOptions,
  formValuesFrom, mechanicalState, missingFields,
} from '../../lib/mechanicalProperties.js';

const STEPS = [
  { id: 'edit', label: 'Modifier' },
  { id: 'confirm', label: 'Confirmer' },
  { id: 'done', label: 'Appliqué' },
];

const PEN_TO_RIB_OPTS = [
  { value: 'LOW', label: 'Normale' },
  { value: 'HIGH', label: 'Haute' },
];
const STARWHEEL_OPTS = [
  { value: 'LOW', label: 'Bas' },
  { value: 'INTERMEDIATE', label: 'Centre' },
  { value: 'HIGH', label: 'Haut' },
];
const CUTTER_OPTS = [
  { value: true, label: 'Activé' },
  { value: false, label: 'Désactivé' },
];
const DRY_LABELED = new Set([0, 50, 100, 150]);

// Z9 only (lib/mechanicalProperties.js). The form starts empty (no default value), is filled
// only by a successful read, and cannot be applied unless that read reported every field.
// Outside the Z9 the backend answers `supported: false`: no field, no restore, nothing sent.
export default function ModifyMechanicalWizard({ open, paper, onClose, onCalibrate, onProfile, onChanged }) {
  const { t } = useTranslation();

  const [step, setStep] = useState('edit');
  const [values, setValues] = useState(EMPTY_FORM);
  const [original, setOriginal] = useState(null);     // GET result (values, serial, family)
  const [loadError, setLoadError] = useState(null);
  const [loading, setLoading] = useState(false);
  const [applying, setApplying] = useState(false);
  const [error, setError] = useState(null);

  useEffect(() => {
    if (!open || !paper?.mediaid) return;
    let cancelled = false;
    setStep('edit');
    setApplying(false);
    setError(null);
    setValues(EMPTY_FORM);
    setOriginal(null);
    setLoadError(null);
    setLoading(true);
    api.getMechanicalProperties(paper.mediaid).then((data) => {
      if (cancelled) return;
      setOriginal(data);
      setValues(formValuesFrom(data));
    }).catch((e) => {
      if (!cancelled) setLoadError(apiErrorText(e.detail, e.status) || e.message);
    }).finally(() => {
      if (!cancelled) setLoading(false);
    });
    return () => { cancelled = true; };
  }, [open, paper?.mediaid]);

  const state = mechanicalState({ data: original, error: loadError, loading });
  const applicable = canApply({ state, values, serial: original?.serial, applying });
  const set = (key) => (v) => setValues((cur) => ({ ...cur, [key]: v }));

  const handleApply = useCallback(async () => {
    const body = buildApplyBody(values, original?.serial);
    if (state !== 'ready' || !body) return;         // never apply an unread or partial form
    setApplying(true);
    setError(null);
    try {
      await api.setMechanicalProperties(paper.mediaid, body);
      onChanged?.();
      setStep('done');
    } catch (e) {
      setError(apiErrorText(e.detail, e.status) || e.message);
    } finally {
      setApplying(false);
    }
  }, [paper, values, original, state, onChanged]);

  const handleRestore = useCallback(async () => {
    // Z9 only, after a read, on the printer that read came from (expected_serial).
    const body = buildRestoreBody(original?.serial);
    if ((state !== 'ready' && state !== 'incomplete') || !body) return;
    setError(null);
    try {
      const data = await api.restoreDefaultPreset(paper.mediaid, body);
      setOriginal(data);
      setValues(formValuesFrom(data));
      onChanged?.();
    } catch (e) {
      setError(apiErrorText(e.detail, e.status) || e.message);
    }
  }, [paper, original, state, onChanged]);

  const localizedSteps = STEPS.map((s) => ({ ...s, label: t(`modify_mechanical.step_${s.id}`) }));
  const missing = original ? missingFields(original) : [];
  const editable = state === 'ready' || state === 'incomplete';
  const dryOpts = dryTimeOptions(original?.dry_time_factor).map((v) => ({
    value: v,
    label: DRY_LABELED.has(v) ? t(`modify_mechanical.dry_time_${v}`) : `${v} %`,
  }));

  const buttonBar = step === 'edit'
    ? { left: { label: t('common.cancel'), onClick: onClose }, primary: { label: t('modify_mechanical.next'), onClick: () => setStep('confirm'), disabled: !applicable } }
    : step === 'confirm'
      ? { left: { label: t('modify_mechanical.back'), onClick: () => setStep('edit') }, primary: { label: applying ? '…' : t('modify_mechanical.apply'), onClick: handleApply, disabled: !applicable } }
      : { primary: { label: t('modify_mechanical.close'), onClick: () => { onClose?.(); } } };

  return (
    <Modal open={open} onClose={onClose} ariaLabel={t('modify_mechanical.title')}>
      <ModalHeader eyebrow={t('modify_mechanical.title')} title={paper?.name || ''} subtitle={t(`modify_mechanical.step_${step}`)} onClose={onClose}/>
      <Stepper steps={localizedSteps} currentId={step}/>

      <div className="flex-1 overflow-y-auto px-[22px] py-5">
        {step === 'edit' && (
          <>
            <StepHero picto={<Picto.settings/>}>
              <p className="text-[12.5px] text-text-muted">{t('modify_mechanical.edit_hint')}</p>
            </StepHero>

            {state === 'loading' && <Banner kind="info">{t('modify_mechanical.loading')}</Banner>}
            {state === 'error' && <Banner kind="danger">{t('modify_mechanical.load_error', { message: loadError })}</Banner>}
            {state === 'unsupported' && <Banner kind="warn">{t('modify_mechanical.unsupported_model')}</Banner>}
            {state === 'incomplete' && (
              <Banner kind="warn">
                {t('modify_mechanical.incomplete', { fields: missing.map((f) => t(FIELD_LABEL_KEYS[f])).join(', ') })}
              </Banner>
            )}
            {error && <div className="mt-3"><Banner kind="danger">{error}</Banner></div>}

            {editable && (
              <>
                <div className="flex items-center justify-end my-4">
                  <button type="button" onClick={handleRestore}
                    className="flex items-center gap-1.5 text-[11.5px] text-text-muted hover:text-text-strong font-medium border border-dashed border-border-soft rounded-md px-2.5 py-1.5 hover:bg-sunken transition-colors">
                    <RotateCcw size={11}/> {t('modify_mechanical.restore_button')}
                  </button>
                </div>

                <div className="space-y-5">
                  <Field label={t('modify_mechanical.pen_to_rib_label')}>
                    <Segmented options={PEN_TO_RIB_OPTS.map((o) => ({ ...o, label: t(`modify_mechanical.pen_to_rib_${o.value}`) }))} value={values.penToRib} onChange={set('penToRib')}/>
                  </Field>
                  <Field label={t('modify_mechanical.dry_time_label')}>
                    <Segmented options={dryOpts} value={values.dryTimeFactor} onChange={set('dryTimeFactor')}/>
                  </Field>
                  <Field label={t('modify_mechanical.star_wheels_label')}>
                    <Segmented options={STARWHEEL_OPTS.map((o) => ({ ...o, label: t(`modify_mechanical.star_wheels_${o.value}`) }))} value={values.starWheels} onChange={set('starWheels')}/>
                  </Field>
                  <Field label={t('modify_mechanical.cutter_label')}>
                    <Segmented options={CUTTER_OPTS.map((o) => ({ ...o, label: t(`modify_mechanical.cutter_${o.value}`) }))} value={values.cutter} onChange={set('cutter')}/>
                  </Field>
                </div>
              </>
            )}
          </>
        )}

        {step === 'confirm' && (
          <>
            <StepHero picto={<Picto.warn/>}>
              <p className="text-base font-semibold text-text-strong">{t('modify_mechanical.confirm_title')}</p>
            </StepHero>
            <Banner kind="info">{t('modify_mechanical.confirm_banner', { name: paper?.name })}</Banner>
            {error && <div className="mt-3"><Banner kind="danger">{error}</Banner></div>}
          </>
        )}

        {step === 'done' && (
          <>
            <StepHero picto={<Picto.success/>}>
              <p className="text-base font-semibold text-text-strong">{t('modify_mechanical.done_title')}</p>
            </StepHero>
            <Banner kind="success">{t('modify_mechanical.done_banner')}</Banner>
            <div className="flex gap-2 mt-5 justify-center">
              {onCalibrate && (
                <button type="button" onClick={() => { onClose?.(); onCalibrate?.(paper); }}
                  className="px-4 py-2 rounded-[7px] text-[12.5px] font-semibold bg-accent hover:bg-accent-press text-white transition-colors">
                  {t('modify_mechanical.action_clc')}
                </button>
              )}
              {onProfile && (
                <button type="button" onClick={() => { onClose?.(); onProfile?.(paper); }}
                  className="px-[14px] py-2 rounded-[7px] text-[12.5px] font-medium border border-border-soft text-text-strong hover:bg-sunken transition-colors">
                  {t('modify_mechanical.action_profile')}
                </button>
              )}
            </div>
          </>
        )}
      </div>

      <WizButtonBar {...buttonBar}/>
    </Modal>
  );
}
