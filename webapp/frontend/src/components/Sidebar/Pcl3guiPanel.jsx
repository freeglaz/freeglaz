import { useState } from 'react';
import { ChevronRight } from 'lucide-react';
import { useTranslation } from 'react-i18next';
import Label from '../ui/Label.jsx';
import {
  pcl3guiStatus, sourcePpiText, formatBytes, formatDuration, formatMegapixels, reserveItems,
} from '../../lib/pcl3guiParams.js';

const DOT = { qualified: 'bg-ok', not_qualified: 'bg-warn', incompatible: 'bg-danger', pending: 'bg-text-faint' };

function Line({ label, children, testid }) {
  return (
    <div className="flex items-baseline justify-between gap-3 py-1" data-testid={testid}>
      <div className="text-xs2 text-text-muted whitespace-nowrap">{label}</div>
      <div className="text-xs2 text-text-strong text-right min-w-0">{children}</div>
    </div>
  );
}

function Detail({ label, children, testid }) {
  return (
    <div className="py-1" data-testid={testid}>
      <div className="text-tiny text-text-faint">{label}</div>
      <div className="text-xs2 text-text-strong leading-snug">{children}</div>
    </div>
  );
}

/**
 * The PCL3GUI raster at a glance (lot 187, freeglaz note 195): what is sent, in which
 * mode, and whether that combination was printed on a Z9. The photographer's facts come
 * first; the technical details and the experimental references sit in a collapsed part.
 * Costs are information, never errors: what blocks or warns is in the preview banners.
 *
 * `info` is PrintPreview.pcl3gui (null before the first preview).
 */
export default function Pcl3guiPanel({ info, advanced }) {
  const { t, i18n } = useTranslation();
  const [open, setOpen] = useState(false);
  const lang = i18n.language;
  const status = pcl3guiStatus(info);
  const req = info?.requested || {};
  const run = info?.qualification || null;
  const cost = info?.cost || null;
  const ppi = info?.raster_ppi;
  const src = sourcePpiText(info, lang);
  const md = (req.max_detail ?? (advanced?.maxDetail ? 'ON' : 'OFF')) === 'ON';
  const unitKey = info?.source_unit === 3 ? 'cm' : info?.source_unit === 1 ? 'none' : 'inch';
  const reserves = reserveItems(info, lang);
  const nf = new Intl.NumberFormat(lang);
  const size = info?.raster_px;

  return (
    <div data-testid="pcl3gui-panel" data-status={status} className="mt-1">
      <Label>{t('print.pcl3gui_title')}</Label>
      <div className="rounded-md bg-sunken px-3 py-2">
        <Line label={t('print.pcl3gui_resolution')} testid="pcl3gui-resolution">
          {ppi ? t('print.pcl3gui_resolution_value', { ppi }) : (src ? t('print.pcl3gui_resolution_source', { ppi: src }) : '—')}
        </Line>
        <Line label={t('print.pcl3gui_mode')} testid="pcl3gui-mode">
          {t('print.pcl3gui_mode_value', {
            quality: req.quality || '—',
            md: md ? t('print.pcl3gui_md_on') : t('print.pcl3gui_md_off'),
          })}
          {req.extra_passes === 'ON' && ` · ${t('print.pcl3gui_extra_passes_on')}`}
        </Line>
        <Line label={t('print.pcl3gui_status')} testid="pcl3gui-status">
          <span className="inline-flex items-center gap-1.5">
            <span className={`inline-block w-2 h-2 rounded-full ${DOT[status]}`} aria-hidden="true"/>
            {t(`print.pcl3gui_status_${status}`)}
          </span>
        </Line>
        {status === 'qualified' && run && info.same_media === false && (
          <p className="text-tiny text-text-muted pb-1" data-testid="pcl3gui-other-media">
            {t('print.pcl3gui_other_media', { media: run.media })}
          </p>
        )}
        {status === 'not_qualified' && (
          <p className="text-tiny text-text-muted pb-1" data-testid="pcl3gui-not-qualified-hint">
            {info?.qualified_on_sheet
              ? t('print.pcl3gui_not_qualified_roll_hint', { ref: info.qualified_on_sheet.reference })
              : t('print.pcl3gui_not_qualified_hint')}
          </p>
        )}
        {reserves.length > 0 && (
          <div className="pb-1" data-testid="pcl3gui-reserves">
            {reserves.map((r) => (
              <p key={r.key} className="text-tiny text-text-muted" data-testid={`pcl3gui-reserve-${r.code}`}>
                {t(r.key, r.params)}
              </p>
            ))}
          </div>
        )}
        {cost && (
          <Line label={t('print.pcl3gui_job')} testid="pcl3gui-cost">
            {t('print.pcl3gui_job_value', {
              mpx: formatMegapixels(cost.pixels, lang),
              time: formatDuration(cost.prepare_s, lang),
            })}
          </Line>
        )}
        {cost?.notes?.includes('long_preparation') && (
          <p className="text-tiny text-text-muted" data-testid="pcl3gui-note-preparation">
            {t('print.pcl3gui_note_long_preparation', { time: formatDuration(cost.prepare_s, lang) })}
          </p>
        )}
        {cost?.notes?.includes('long_transmission') && (
          <p className="text-tiny text-text-muted" data-testid="pcl3gui-note-transmission">
            {t('print.pcl3gui_note_long_transmission', { time: formatDuration(cost.send_max_s, lang) })}
          </p>
        )}

        <button type="button" onClick={() => setOpen((o) => !o)} aria-expanded={open}
                data-testid="pcl3gui-details-toggle"
                className="mt-1 flex items-center gap-1 text-tiny text-text-muted hover:text-text-strong">
          <ChevronRight size={10} strokeWidth={2.5} aria-hidden="true"
                        className={`transition-transform ${open ? 'rotate-90' : ''}`}/>
          {t('print.pcl3gui_details')}
        </button>
        {open && (
          <div className="pt-1 pb-1 border-t border-border-soft mt-1" data-testid="pcl3gui-details">
            <Detail label={t('print.pcl3gui_d_file')}>
              {src ? t(`print.pcl3gui_d_file_value_${unitKey}`, { ppi: src }) : '—'}
            </Detail>
            <Detail label={t('print.pcl3gui_d_raster')}>
              {ppi ? t('print.pcl3gui_d_raster_value', { ppi }) : '—'}
            </Detail>
            {size && (
              <Detail label={t('print.pcl3gui_d_size')} testid="pcl3gui-d-size">
                {t('print.pcl3gui_d_size_value', {
                  w: nf.format(size[0]), h: nf.format(size[1]),
                  bytes: nf.format(info.row_bytes_estimate ?? 0),
                  len: nf.format(info.page_length_mm ?? 0),
                })}
              </Detail>
            )}
            <Detail label={t('print.pcl3gui_d_requested')} testid="pcl3gui-d-requested">
              <span className="font-mono text-tiny">
                PRINTQUALITY = {req.quality || '—'} · MAXDETAIL = {req.max_detail || '—'}
                {' '}· EXTRAPASSES = {req.extra_passes || 'OFF'}
              </span>
            </Detail>
            <Detail label={t('print.pcl3gui_d_declared')} testid="pcl3gui-d-declared">
              {info?.declared_mode
                ? t('print.pcl3gui_d_declared_live', {
                  h: info.declared_mode.horiz_ppi, v: info.declared_mode.vert_ppi,
                  passes: info.declared_mode.passes,
                  direction: t(`print.pcl3gui_direction_${info.declared_mode.direction}`,
                    { defaultValue: info.declared_mode.direction }),
                })
                : info?.printer_modes?.read
                  ? t('print.pcl3gui_d_declared_none')
                  : info?.declared_rendering_ppi
                    ? t('print.pcl3gui_d_declared_table', { ppi: info.declared_rendering_ppi })
                    : '—'}
            </Detail>
            <Detail label={t('print.pcl3gui_d_observed')} testid="pcl3gui-d-observed">
              {run
                ? t('print.pcl3gui_d_observed_value', {
                  mode: run.recorded_mode, passes: run.passes, printer: run.printer,
                  firmware: run.firmware, media: run.media, date: run.date, ref: run.reference,
                  source: t(`print.pcl3gui_source_${run.media_source}`, { defaultValue: run.media_source }),
                  pw: nf.format(run.max_width_px ?? 0), ph: nf.format(run.max_rows ?? 0),
                })
                : t('print.pcl3gui_d_observed_none')}
            </Detail>
            <Detail label={t('print.pcl3gui_d_recorded')} testid="pcl3gui-d-recorded">
              {t('print.pcl3gui_d_recorded_value')}
            </Detail>
            {cost && (
              <>
                <Detail label={t('print.pcl3gui_d_volume')}>
                  {t('print.pcl3gui_d_volume_value', {
                    raster: formatBytes(cost.raster_bytes, lang),
                    source: formatBytes(cost.source_bytes, lang),
                  })}
                </Detail>
                <Detail label={t('print.pcl3gui_d_prn')} testid="pcl3gui-d-prn">
                  {t('print.pcl3gui_d_prn_value', { size: formatBytes(cost.prn_max_bytes, lang) })}
                </Detail>
                <Detail label={t('print.pcl3gui_d_disk')}>
                  {cost.disk_free_bytes != null
                    ? t('print.pcl3gui_d_disk_value', { need: formatBytes(cost.temp_disk_bytes, lang), free: formatBytes(cost.disk_free_bytes, lang) })
                    : formatBytes(cost.temp_disk_bytes, lang)}
                </Detail>
                <Detail label={t('print.pcl3gui_d_send')}>
                  {t('print.pcl3gui_d_send_value', { time: formatDuration(cost.send_max_s, lang) })}
                </Detail>
              </>
            )}
          </div>
        )}
      </div>
    </div>
  );
}
