import { useState } from 'react';
import { ChevronRight, Crosshair, RotateCcw, HelpCircle } from 'lucide-react';
import { useTranslation } from 'react-i18next';
import Toggle from '../ui/Toggle.jsx';
import Select from '../ui/Select.jsx';
import { QUANTIZATION_METHODS, DEFAULT_QUANTIZATION, quantizationState } from '../../lib/quantization.js';
import { comboDeclared, extraPassesShown } from '../../lib/pcl3guiParams.js';
import { transmissionNote } from '../../lib/technicalDetails.js';

function Row({ label, help, children }) {
  return (
    <div className="flex items-center justify-between gap-3 py-1.5">
      <div className="text-sm2 text-text-strong font-normal whitespace-nowrap flex items-center gap-1">
        <span>{label}</span>
        {help && (
          // Same help as the settings' fields (ui/Field): a native tooltip on a span.
          <span title={help} aria-label={help} className="inline-flex cursor-help">
            <HelpCircle size={11} strokeWidth={2} className="text-text-muted/70" aria-hidden="true"/>
          </span>
        )}
      </div>
      <div>{children}</div>
    </div>
  );
}

function MmInput({ value, onChange, hint = '', disabled = false }) {
  return (
    <div className={`flex items-center gap-1.5 font-mono text-xs bg-sunken px-2.5 py-1 rounded
                     ${hint ? 'text-text-faint italic' : 'text-text-strong'} ${disabled ? 'opacity-60' : ''}`}>
      <input
        type="text"
        disabled={disabled}
        value={value.toFixed(1)}
        onChange={(e) => { const n = parseFloat(e.target.value); if (!isNaN(n)) onChange?.(n); }}
        className="w-12 bg-transparent outline-none text-right tabular-nums"
        title={hint || undefined}/>
      <span className="text-text-faint">mm</span>
    </div>
  );
}

/**
 * Collapsible section. Collapsed by default — 90% of prints never touch it.
 *
 * **Position X / Position Y** (bug resolved): **absolute** values in mm
 * from the top-left corner of the sheet, consistent with native Z9 PJL and
 * graphic standards. When `value.positionX` is null (initial state / after a
 * "Center" click), the inputs display in italic the auto-centered position
 * computed from `autoX` / `autoY`.
 *
 * @param {{
 *   value: { positionX: number|null, positionY: number|null, ... },
 *   onChange: (patch:any) => void,
 *   autoX?: number, autoY?: number,
 *   onPositionReset?: () => void,
 *   centerDisabled?: boolean,
 *   disabled?: boolean,
 * }} props
 *
 * `centerDisabled` drives the "Center" button (computed in App, roll-aware):
 * sheet = disabled at the auto position; roll = disabled once X is on the
 * horizontal center. It is distinct from `isAuto` (which only styles the
 * italic placeholder of the position inputs).
 */
export default function AdvancedSection({
  value, onChange,
  autoX = 0, autoY = 0,
  onPositionReset, centerDisabled = false, onRotate90,
  xLocked = false,
  quality = 'HIGH', pcl3gui = null, preview = null,
  disabled = false,
}) {
  const { t } = useTranslation();
  // How the values travel on the chosen path: the one difference the photographer needs.
  const transmission = transmissionNote(value.pdl === 'PCL3GUI' ? 'PCL3GUI' : 'PDF', preview);
  // The 16 -> 8-bit reduction only matters for a 16-bit source on PCL3GUI; the choice is
  // kept across files and paths, never applied where nothing is reduced.
  const quant = quantizationState(value.pdl === 'PCL3GUI' ? 'PCL3GUI' : 'PDF', preview?.source?.bits ?? null);
  const method = value.quantization || DEFAULT_QUANTIZATION;
  const [open, setOpen] = useState(false);
  const upd = (patch) => onChange?.({ ...value, ...patch });

  // If the position has never been touched by the user (null), we display
  // the auto center in italic as an informative placeholder. As soon as a
  // value is typed, we store the number as-is.
  const isAuto = value.positionX == null && value.positionY == null;
  const dispX  = value.positionX ?? autoX;
  const dispY  = value.positionY ?? autoY;

  return (
    <div className={disabled ? 'opacity-50 pointer-events-none' : ''}>
      <button
        type="button"
        onClick={() => setOpen((o) => !o)}
        aria-expanded={open}
        className="flex items-center gap-1.5 text-xs2 text-text-muted font-semibold tracking-wider uppercase py-2 pt-2 pb-3 hover:text-text-strong w-full">
        <ChevronRight size={11} strokeWidth={2.5} aria-hidden="true" className={`transition-transform ${open ? 'rotate-90' : ''}`}/>
        {t('print.advanced_label')}
      </button>
      {open && (
        <div className="pb-2">
          <Row label={t('print.advanced_position_x')}>
            <MmInput
              value={dispX}
              onChange={(v) => upd({ positionX: v })}
              disabled={xLocked}
              hint={xLocked ? t('print.z9pro_roll_centred')
                : (isAuto ? t('print.advanced_hint_auto_centered') : '')}/>
          </Row>
          <Row label={t('print.advanced_position_y')}>
            <MmInput
              value={dispY}
              onChange={(v) => upd({ positionY: v })}
              hint={isAuto ? t('print.advanced_hint_auto_centered') : ''}/>
          </Row>
          <Row label={t('print.advanced_center_image')}>
            <button
              type="button"
              onClick={() => onPositionReset?.()}
              disabled={centerDisabled}
              title={t('print.advanced_center_tooltip')}
              className="inline-flex items-center gap-1.5 px-2.5 py-1 rounded bg-sunken
                         hover:bg-sunken-deep text-xs2 text-text-strong font-medium
                         disabled:opacity-40 disabled:cursor-not-allowed transition-colors">
              <Crosshair size={11} strokeWidth={2}/>
              {t('print.advanced_center_button')}
            </button>
          </Row>
          <Row label={t('print.advanced_orientation')}>
            <div className="flex items-center gap-2">
              <span className="font-mono text-xs2 text-text-strong tabular-nums w-8 text-right">
                {value.orientation || 0}°
              </span>
              {/* Source indicator: auto-fit (initial suggestion) vs manual
                  (the user rotated → takes priority over auto). Hidden at an
                  untouched 0° (default neutral state). */}
              {(value.orientation || value.orientationTouched) ? (
                <span className="text-[10px] text-text-faint italic">
                  {value.orientationTouched
                    ? t('print.advanced_orientation_manual')
                    : t('print.advanced_orientation_auto')}
                </span>
              ) : null}
              <button
                type="button"
                onClick={() => onRotate90?.()}
                title={t('print.advanced_orientation_tooltip')}
                className="inline-flex items-center gap-1.5 px-2.5 py-1 rounded bg-sunken
                           hover:bg-sunken-deep text-xs2 text-text-strong font-medium
                           transition-colors ml-auto">
                <RotateCcw size={11} strokeWidth={2}/>
                {t('print.advanced_orientation_button')}
              </button>
            </div>
          </Row>
          <Row label={t('print.advanced_max_detail')} help={t('print.max_detail_help')}>
            {/* One switch for both print paths, independent of the file's resolution
                (lot 187): sent as it is (lib/pcl3guiParams.js). */}
            <Toggle on={!!value.maxDetail}
                    onChange={(v) => upd({ maxDetail: v })}/>
          </Row>
          {value.pdl === 'PCL3GUI' && comboDeclared(pcl3gui, quality, value.maxDetail ? 'ON' : 'OFF',
            value.extraPasses ? 'ON' : 'OFF') === false && (
            <p className="text-xs text-text-faint pb-1" data-testid="pcl3gui-undeclared-hint">
              {t('print.pcl3gui_undeclared_hint')}
            </p>
          )}
          {extraPassesShown(value, pcl3gui, quality) && (
            <Row label={t('print.advanced_extra_passes')}>
              <Toggle on={!!value.extraPasses} onChange={(v) => upd({ extraPasses: v })}/>
            </Row>
          )}
          {value.pdl !== 'PCL3GUI' && value.extraPasses && (
            // Chosen on PCL3GUI, kept for it, not sent by the PDF path: said, not hidden.
            <p className="text-xs text-text-faint pb-1" data-testid="extra-passes-note">
              {t('print.extra_passes_not_sent_pdf')}
            </p>
          )}
          <Row label={t('print.advanced_dry_time')}>
            <Select value={value.dryTime} onChange={(v) => upd({ dryTime: v })}
                    options={[
                      { value: 'Normal', label: t('print.advanced_dry_time_normal') },
                      { value: 'Étendu', label: t('print.advanced_dry_time_extended') },
                    ]}/>
          </Row>
          <Row label={t('print.advanced_render_mode')}>
            <Select value={value.renderMode} onChange={(v) => upd({ renderMode: v })}
                    options={[
                      { value: 'Couleur', label: t('print.advanced_render_color') },
                      { value: 'Niveaux de gris', label: t('print.advanced_render_grayscale') },
                    ]}/>
          </Row>
          <Row label={t('print.advanced_pdl')} help={t('print.engine_from_settings')}>
            {/* Chosen in Settings → Printing for every print; shown here, not chosen here. */}
            <span className="text-sm2 text-text-strong" data-testid="print-engine">
              {t(value.pdl === 'PCL3GUI' ? 'print.advanced_pdl_pcl3gui' : 'print.advanced_pdl_pdf')}
            </span>
          </Row>
          <p className="text-xs text-text-faint pb-1" data-testid="transmission-note">
            {t(transmission.key, transmission.params)}
          </p>
          {quant !== 'hidden' && (
            // Label above the choice: the method names are too long to share one line with it.
            <div className="py-1.5" data-testid="quantization" data-state={quant}>
              <div className={`text-sm2 font-normal pb-1 ${quant === 'active' ? 'text-text-strong' : 'text-text-faint'}`}>
                {t('print.advanced_quantization')}
              </div>
              <div className="flex justify-end">
                {quant === 'active' ? (
                  <Select value={method} placement="top"
                          onChange={(v) => upd({ quantization: v })}
                          options={QUANTIZATION_METHODS.map((m) => ({
                            value: m, label: t(`print.advanced_quantization_${m}`),
                          }))}/>
                ) : (
                  // 8-bit source: nothing to reduce. Shown, disabled; the method stays chosen.
                  <Select value={method} disabled
                          options={[{ value: method, label: t('print.advanced_quantization_not_needed_value') }]}/>
                )}
              </div>
              <p className="text-xs text-text-faint pt-1">
                {quant === 'active'
                  ? t(`print.advanced_quantization_${method}_hint`)
                  : t('print.advanced_quantization_not_needed')}
              </p>
            </div>
          )}
        </div>
      )}
    </div>
  );
}
