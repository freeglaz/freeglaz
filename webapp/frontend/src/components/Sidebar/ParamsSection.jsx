import { useTranslation } from 'react-i18next';
import Label from '../ui/Label.jsx';
import Field from '../ui/Field.jsx';
import Segmented from '../ui/Segmented.jsx';
import Stepper from '../ui/Stepper.jsx';
import { copiesEstimate } from '../../lib/copies.js';

/**
 * 3 controls only. No "Dimensions" section — this is non-negotiable,
 * see DESIGN_INTENT.md §1.
 *
 * `glossSupported`: if false (paper that does not support GE — typically
 * matte paper), the Gloss toggle is grayed out independently of the global
 * `disabled` state; the value shown and sent is then 'off' (lib/glossPolicy.js).
 *
 * `gloss`: the Gloss Enhancer state of lib/glossPolicy.js. For a file freeglaz converted
 * for this paper, one discreet sentence by the control says that the setting is the
 * conversion's, or that an explicit choice differs from it, with a button to take the
 * conversion's setting (`onTakeConversionGloss`). Nothing is changed for the user.
 */
export default function ParamsSection({
  value, onChange, disabled = false, glossSupported = true, glossUnavailableKey = null,
  qualityOptions = null, copiesInfo = null, gloss = null, onTakeConversionGloss = null,
}) {
  const { t, i18n } = useTranslation();
  const estimate = copiesEstimate(copiesInfo, value?.copies, i18n.language);
  const currentReason = (qualityOptions || []).find(
    (o) => typeof o === 'object' && o.value === value?.quality && o.disabled)?.reason || null;
  const upd = (patch) => onChange?.({ ...value, ...patch });
  const glossOptions = [
    { value: 'image', label: t('print.gloss_enhancer_option_image') },
    { value: 'off',   label: t('print.gloss_enhancer_option_off') },
  ];
  // Not allowed: said by its cause (lib/glossPolicy.js glossUnavailableKey), an unread
  // capability never as an incompatibility.
  const glossHelp = glossSupported
    ? t('print.gloss_enhancer_help_default')
    : t(glossUnavailableKey || 'print.gloss_enhancer_help_unsupported');
  return (
    <>
      <Label>{t('print.section_params')}</Label>
      <Field label={t('print.gloss_enhancer_label')} help={glossHelp} dim={disabled}>
        <Segmented
          options={glossOptions}
          value={value.gloss}
          onChange={(v) => upd({ gloss: v })}
          disabled={disabled || !glossSupported}/>
        {glossSupported && gloss?.conversion && (
          <div className="text-xs text-text-faint pt-1" data-testid="gloss-note"
               data-kind={gloss.conflict ? 'conflict' : 'conversion'}>
            {gloss.conflict
              ? t('print.gloss_conversion_differs', {
                conversion: t(`print.gloss_enhancer_option_${gloss.conversion}`) })
              : t('print.gloss_as_conversion')}
            {gloss.conflict && onTakeConversionGloss && (
              <button type="button" onClick={onTakeConversionGloss} disabled={disabled}
                      data-testid="gloss-take-conversion"
                      className="block mt-1 underline underline-offset-2 text-text-muted hover:text-text-strong">
                {t('print.gloss_take_conversion')}
              </button>
            )}
          </div>
        )}
      </Field>
      <Field label={t('print.quality_label')} dim={disabled}>
        {/* qualityOptions: the PCL3GUI path offers the qualities the paper declares
            (lib/pcl3guiParams.js); the PDF path keeps its three values. One vocabulary
            for both paths (Best / Normal / Fast); the values sent stay HIGH / NORMAL / FAST. */}
        <Segmented
          options={(qualityOptions || ['HIGH', 'NORMAL', 'FAST']).map((o) => (typeof o === 'string'
            ? { value: o, label: t(`print.quality_${o}`) }
            : { ...o, label: t(`print.quality_${o.value}`),
              title: o.reason ? t(`print.quality_${o.reason}`) : undefined }))}
          value={value.quality} onChange={(v) => upd({ quality: v })} disabled={disabled}/>
        {/* A quality kept from the other path that this one does not offer for the paper:
            never changed silently, said next to it (note 198, Q4). */}
        {currentReason && (
          <p className="text-xs text-text-faint pt-1" data-testid="quality-note">
            {t(`print.quality_kept_${currentReason}`)}
          </p>
        )}
      </Field>
      <Field label={t('print.copies_label')} dim={disabled}>
        <Stepper value={value.copies} onChange={(v) => upd({ copies: v })} disabled={disabled}/>
      </Field>
      {/* N copies: one job copied by the printer; the paper is an estimate (lot 186). */}
      {estimate && (
        <p data-testid="copies-estimate" className="text-tiny text-text-faint -mt-1 mb-2"
           title={t('print.copies_estimate_hint')}>
          {t(estimate.key, estimate.params)}
        </p>
      )}
    </>
  );
}
