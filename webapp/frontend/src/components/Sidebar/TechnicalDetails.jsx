import { useState } from 'react';
import { ChevronRight } from 'lucide-react';
import { useTranslation } from 'react-i18next';
import { messagesOf, messageText } from '../../lib/previewMessages.js';
import { detailsModel } from '../../lib/technicalDetails.js';
import {
  formatBytes, formatDuration, formatMegapixels, reserveItems,
} from '../../lib/pcl3guiParams.js';

function Section({ title, children, testid }) {
  return (
    <div className="pt-2 first:pt-0" data-testid={testid}>
      <div className="text-micro font-medium tracking-[0.08em] uppercase text-text-faint pb-0.5">{title}</div>
      {children}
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

// PDF path: beyond what ISO 32000 advises, not verified on the Z9 (never a refusal).
const PDF_UNVERIFIED = ['pdf_page_over_200in', 'pdf_stream_over_2gib'];

/**
 * Technical details of the print, both paths (note 198): one organisation, collapsed by
 * default, whose content follows the print path. File and output, print mode, and on the
 * PCL3GUI path its qualification and the cost of the job. What the photographer needs to
 * print is elsewhere (preview, paper card, settings); nothing here is a warning, and no
 * laboratory reference is shown.
 *
 * `preview` is the mapped PrintPreview; `requested` the PJL values the job sends.
 */
export default function TechnicalDetails({ preview, pdl, requested, quantization, provenance = null,
  disabled = false }) {
  const { t, i18n } = useTranslation();
  const [open, setOpen] = useState(false);
  const lang = i18n.language;
  const nf = new Intl.NumberFormat(lang);
  const m = detailsModel(preview, pdl, lang);
  const p = preview?.pcl3gui || null;
  const run = p?.qualification || null;
  const cost = p?.cost || null;
  // PDF path: what building the PDF needs (estimates from the TIFF's header) and what the
  // computer has now; the same "Job" section as the PCL3GUI path's cost.
  const pdfCost = !m.pcl3gui ? (preview?.pdf || null) : null;
  const technical = messagesOf(preview, 'technical').map((x) => x.code);
  const reserves = reserveItems(p, lang);
  const unitKey = m.unit === 3 ? 'cm' : m.unit === 1 ? 'none' : 'inch';
  const conv = provenance?.kind === 'icc_conversion' ? provenance : null;

  return (
    <div className={disabled ? 'opacity-50 pointer-events-none' : ''} data-testid="technical-details" data-pdl={m.pcl3gui ? 'PCL3GUI' : 'PDF'}>
      <button
        type="button"
        onClick={() => setOpen((o) => !o)}
        aria-expanded={open}
        data-testid="technical-details-toggle"
        className="flex items-center gap-1.5 text-xs2 text-text-muted font-semibold tracking-wider uppercase py-2 pb-3 hover:text-text-strong w-full">
        <ChevronRight size={11} strokeWidth={2.5} aria-hidden="true" className={`transition-transform ${open ? 'rotate-90' : ''}`}/>
        {t('print.details_label')}
      </button>
      {open && (
        <div className="rounded-md bg-sunken px-3 py-2 mb-2" data-testid="technical-details-body">
          <Section title={t('print.details_file')} testid="details-file">
            <Detail label={t('print.details_file_resolution')}>
              {m.ppiText ? t(`print.details_file_resolution_${unitKey}`, { ppi: m.ppiText }) : '—'}
            </Detail>
            <Detail label={t('print.details_file_depth')}>
              {m.bits ? t('print.details_bits', { bits: m.bits }) : '—'}
            </Detail>
            {conv && (
              <Detail label={t('print.details_file_converted')} testid="details-file-converted">
                {t('print.details_file_converted_value', {
                  source: conv.source?.name || '—',
                  intent: t(`convert.gamut_${conv.gamut_intent}`, { defaultValue: conv.gamut_intent }),
                  paper: conv.paper?.name || '—',
                  profile: conv.destination_profile || '—',
                  // the words of the Gloss Enhancer setting, not ON / OFF (§14)
                  ge: t(`print.gloss_enhancer_option_${conv.gloss_enhancer === 'FULLPAGE' ? 'image' : 'off'}`),
                })}
                {conv.image_aware && ` · ${t('print.details_file_converted_ia')}`}
              </Detail>
            )}
          </Section>

          <Section title={t('print.details_output')} testid="details-output">
            {m.pcl3gui ? (
              <>
                <Detail label={t('print.details_output_raster')}>
                  {p?.raster_ppi ? t('print.details_output_raster_value', { ppi: p.raster_ppi }) : '—'}
                </Detail>
                <Detail label={t('print.details_output_values')}>
                  {m.bits === 16
                    ? t('print.details_output_reduced', { method: t(`print.advanced_quantization_${quantization}`) })
                    : t('print.details_output_unchanged_8')}
                </Detail>
              </>
            ) : (
              <Detail label={t('print.details_output_pdf')}>
                {t('print.details_output_pdf_value')}
                {technical.includes('pdf_promoted_16bit') && ` ${t('print.details_output_pdf_promoted', { bits: m.bits })}`}
              </Detail>
            )}
          </Section>

          <Section title={t('print.details_mode')} testid="details-mode">
            <Detail label={t('print.details_mode_requested')} testid="details-mode-requested">
              <span className="font-mono text-tiny">
                {[
                  `PRINTQUALITY = ${requested?.quality || '—'}`,
                  `MAXDETAIL = ${requested?.max_detail || '—'}`,
                  // written only when ON (the PCL3GUI path leaves the variable out otherwise)
                  m.pcl3gui && requested?.extra_passes === 'ON' && 'EXTRAPASSES = ON',
                  `RENDERMODE = ${requested?.rendermode || 'COLOR'}`,
                  `GLOSSENHANCER = ${requested?.gloss_enhancer || '—'}`,
                ].filter(Boolean).join(' · ')}
              </span>
            </Detail>
            {m.pcl3gui && (
              <Detail label={t('print.details_mode_declared')} testid="details-mode-declared">
                {p?.declared_mode
                  ? t('print.pcl3gui_d_declared_live', {
                    h: p.declared_mode.horiz_ppi, v: p.declared_mode.vert_ppi,
                    passes: p.declared_mode.passes,
                    direction: t(`print.pcl3gui_direction_${p.declared_mode.direction}`,
                      { defaultValue: p.declared_mode.direction }),
                  })
                  : p?.printer_modes?.read
                    ? t('print.pcl3gui_d_declared_none')
                    : p?.declared_rendering_ppi
                      ? t('print.pcl3gui_d_declared_table', { ppi: p.declared_rendering_ppi })
                      : '—'}
              </Detail>
            )}
            {m.pcl3gui && (
              <Detail label={t('print.details_mode_recorded')} testid="details-mode-recorded">
                {t('print.details_mode_recorded_value')}
              </Detail>
            )}
          </Section>

          {m.pcl3gui && (
            <Section title={t('print.details_qualification')} testid="details-qualification">
              <Detail label={t('print.details_qualification_status')} testid="details-qualification-status">
                {t(`print.details_qualification_${m.status}`)}
              </Detail>
              {run && (
                <Detail label={t('print.details_qualification_print')} testid="details-qualification-print">
                  {t('print.details_qualification_print_value', {
                    mode: run.recorded_mode, passes: run.passes, printer: run.printer,
                    firmware: run.firmware, media: run.media, date: run.date,
                    source: t(`print.pcl3gui_source_${run.media_source}`, { defaultValue: run.media_source }),
                    pw: nf.format(run.max_width_px ?? 0), ph: nf.format(run.max_rows ?? 0),
                  })}
                  {p.same_media === false && ` ${t('print.pcl3gui_other_media', { media: run.media })}`}
                </Detail>
              )}
              {technical.includes('pcl3gui_mode_not_declared') && (
                <p className="text-tiny text-text-muted py-0.5">{t('preview_msg.pcl3gui_mode_not_declared')}</p>
              )}
              {technical.includes('pcl3gui_finer_than_rendering') && (
                <p className="text-tiny text-text-muted py-0.5">
                  {t('preview_msg.pcl3gui_finer_than_rendering', { ppi: p.raster_ppi, rendering_ppi: p.declared_rendering_ppi })}
                </p>
              )}
              {reserves.map((r) => (
                <p key={r.key} className="text-tiny text-text-muted py-0.5" data-testid={`details-reserve-${r.code}`}>
                  {t(r.key, r.params)}
                </p>
              ))}
            </Section>
          )}

          {m.pcl3gui && cost && (
            <Section title={t('print.details_job')} testid="details-job">
              {p.raster_px && (
                <Detail label={t('print.pcl3gui_d_size')}>
                  {t('print.pcl3gui_d_size_value', {
                    w: nf.format(p.raster_px[0]), h: nf.format(p.raster_px[1]),
                    bytes: nf.format(p.row_bytes_estimate ?? 0), len: nf.format(p.page_length_mm ?? 0),
                  })}
                </Detail>
              )}
              <Detail label={t('print.pcl3gui_d_volume')}>
                {t('print.pcl3gui_d_volume_value', {
                  raster: formatBytes(cost.raster_bytes, lang), source: formatBytes(cost.source_bytes, lang),
                })}
              </Detail>
              <Detail label={t('print.details_job_preparation')}>
                {t('print.details_job_preparation_value', {
                  mpx: formatMegapixels(cost.pixels, lang), time: formatDuration(cost.prepare_s, lang),
                })}
              </Detail>
              <Detail label={t('print.pcl3gui_d_prn')}>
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
            </Section>
          )}

          {pdfCost && (
            <Section title={t('print.details_job')} testid="details-job-pdf">
              <Detail label={t('print.pcl3gui_d_volume')}>
                {t('print.pdf_d_volume_value', {
                  file: formatBytes(pdfCost.source_bytes, lang), decoded: formatBytes(pdfCost.decoded_bytes, lang),
                  bits: pdfCost.bits, channels: pdfCost.channels, pixels: formatBytes(pdfCost.pdf_pixel_bytes, lang),
                })}
                {pdfCost.extra_channels > 0 && ` ${t('print.pdf_d_extra_channels')}`}
              </Detail>
              <Detail label={t('print.details_job_preparation')}>
                {t('print.details_job_preparation_value', {
                  mpx: formatMegapixels(pdfCost.width * pdfCost.height, lang), time: formatDuration(pdfCost.prepare_s, lang),
                })}
              </Detail>
              <Detail label={t('print.pdf_d_memory')}>
                {t('print.pdf_d_memory_value', {
                  need: formatBytes(pdfCost.memory_estimate_bytes, lang), min: formatBytes(pdfCost.memory_min_bytes, lang),
                  max: formatBytes(pdfCost.memory_max_bytes, lang),
                })}
                {pdfCost.memory_available_bytes != null
                  && ` (${t('print.pdf_d_memory_available', { available: formatBytes(pdfCost.memory_available_bytes, lang) })})`}
              </Detail>
              <Detail label={t('print.pdf_d_pdf')}>
                {t('print.pdf_d_pdf_value', {
                  size: formatBytes(pdfCost.pdf_estimate_bytes, lang), max: formatBytes(pdfCost.stream_max_bytes, lang),
                })}
              </Detail>
              <Detail label={t('print.pcl3gui_d_disk')}>
                {pdfCost.disk_free_bytes != null
                  ? t('print.pcl3gui_d_disk_value', { need: formatBytes(pdfCost.temp_disk_estimate_bytes, lang), free: formatBytes(pdfCost.disk_free_bytes, lang) })
                  : formatBytes(pdfCost.temp_disk_estimate_bytes, lang)}
              </Detail>
              <Detail label={t('print.pcl3gui_d_send')}>
                {t('print.pdf_d_send_value', { time: formatDuration(pdfCost.send_s, lang) })}
              </Detail>
              {messagesOf(preview, 'technical').filter((x) => PDF_UNVERIFIED.includes(x.code)).map((x) => (
                <p key={x.code} className="text-tiny text-text-muted py-0.5" data-testid={`details-unverified-${x.code}`}>
                  {messageText(t, (k) => i18n.exists(k), x, lang)}
                </p>
              ))}
            </Section>
          )}
        </div>
      )}
    </div>
  );
}
