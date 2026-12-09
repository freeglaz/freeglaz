import { useTranslation } from 'react-i18next';
import { UIState } from '../../lib/state-machine.js';
import Label from '../ui/Label.jsx';
import PaperCard from '../PaperCard/PaperCard.jsx';
import ParamsSection from './ParamsSection.jsx';
import AdvancedSection from './AdvancedSection.jsx';
import TechnicalDetails from './TechnicalDetails.jsx';
import { qualityOptions, backendMaxDetail, backendExtraPasses, pjlQuality } from '../../lib/pcl3guiParams.js';
import { DEFAULT_QUANTIZATION } from '../../lib/quantization.js';
import { glossUnavailableKey } from '../../lib/glossPolicy.js';
import PrintButton from './PrintButton.jsx';
import { Z9RestartBanner } from '../Z9Restart/Z9Restart.jsx';

/**
 * Right panel, 380px wide, flex-col layout with a pinned footer.
 *
 * @param {{
 *   state: string,
 *   paper: import('../../api/types').Paper | null,
 *   file:  import('../../api/types').FileWithPreview | null,
 *   params: any, onParamsChange: (p:any) => void,
 *   advanced: any, onAdvancedChange: (a:any) => void,
 *   printJob: { step: string|null, fraction: number|null, startedAt: number|null } | null,
 *   onPrint: () => void, onCancel: () => void,
 * }} props
 */
export default function Sidebar({
  state, paper, file,
  params, onParamsChange, gloss = null, onTakeConversionGloss = null,
  advanced, onAdvancedChange,
  autoX = 0, autoY = 0,
  onPositionReset, centerDisabled = false, onRotate90, xLocked = false,
  printJob = null, geomStale = false, onPrint, onCancel,
}) {
  const { t } = useTranslation();
  const dimAll = state === UIState.D_NOPAPER;
  // The ICC dot reflects the backend's decision DIRECTLY
  // (file.info.icc_status). No derivation from the UI state — the previous
  // derivation forced iccStatus='match' as soon as state===B_READY,
  // which silently masked the backend's 'unknown' values
  // (cf. bug in Docs/freeglaz_Webapp_Roadmap.md). With no paper we reset to
  // 'none' — there is simply nothing to compare.
  const iccStatus = state === UIState.D_NOPAPER
    ? 'none'
    : (file?.info?.icc_status ?? 'none');
  // No fabricated fallback: if the file has no ICC profile, we display
  // null and PaperCard renders "—". Any fabricated value would be a silent
  // assumption (cf. core mission, §1 roadmap).
  const fileProfile = file?.info?.icc_profile || null;
  const iccReason   = file?.preview?.icc_match_reason || null;
  // The paper profile name comes from the backend preview (/api/print/preview
  // returns paper_icc_name via authoritative SOAP get_profile). If no file is
  // loaded yet, paper.icc_profile is null — the badge falls to 'none' (neutral).
  const paperWithIcc = paper ? {
    ...paper,
    icc_profile: file?.preview?.paper_icc_name ?? paper.icc_profile,
  } : null;

  return (
    <aside className="w-[380px] bg-bg border-l border-border-soft flex flex-col">
      <header className="px-5 pt-4 pb-3.5 flex items-center gap-2.5">
        <div className="w-[18px] h-[18px] rounded-[5px]"
             style={{ background: 'conic-gradient(from 90deg, var(--accent), var(--text-strong) 75%, var(--accent))' }}/>
        <h1 className="text-[13.5px] font-semibold text-text-strong tracking-tight whitespace-nowrap">
          {t('print.sidebar_app_title')}
        </h1>
      </header>

      <div className="flex-1 px-5 overflow-y-auto no-scrollbar">
        {/* a Z9 restart advised after a SOL print: before the next job (does not block) */}
        <Z9RestartBanner className="mb-3"/>
        <Label>{t('print.sidebar_paper_loaded')}</Label>
        <PaperCard
          paper={paperWithIcc}
          iccStatus={iccStatus}
          fileProfile={fileProfile}
          iccReason={iccReason}
          iccReasonCode={file?.preview?.icc_match_reason_code ?? null}
          hasFile={Boolean(file)}/>
        {xLocked && (
          <p className="mt-2 text-xs2 text-text-muted" data-testid="z9pro-roll-centred">
            {t('print.z9pro_roll_centred')}
          </p>
        )}

        <div className="h-5"/>
        <ParamsSection
          value={params}
          onChange={onParamsChange}
          disabled={dimAll}
          glossSupported={paper?.gloss_enhancer_supported === true}
          glossUnavailableKey={glossUnavailableKey(paper)}
          gloss={gloss}
          onTakeConversionGloss={onTakeConversionGloss}
          qualityOptions={qualityOptions(advanced?.pdl, file?.preview?.pcl3gui, params?.quality)}
          copiesInfo={file?.preview?.copies ?? null}/>

        <div className="h-2"/>
        <AdvancedSection
          value={advanced}
          onChange={onAdvancedChange}
          autoX={autoX}
          autoY={autoY}
          onPositionReset={onPositionReset}
          centerDisabled={centerDisabled}
          onRotate90={onRotate90}
          xLocked={xLocked}
          quality={params?.quality}
          preview={file?.preview ?? null}
          pcl3gui={file?.preview?.pcl3gui ?? null}
          disabled={dimAll}/>

        {/* One organisation for both print paths, its content following the path
            (note 198); collapsed, like the advanced settings. */}
        {file && (
          <TechnicalDetails
            preview={file.preview ?? null}
            pdl={advanced?.pdl === 'PCL3GUI' ? 'PCL3GUI' : 'PDF'}
            quantization={advanced?.quantization || DEFAULT_QUANTIZATION}
            provenance={file.info?.provenance ?? null}
            // The values written in the PJL, as each path writes them (not the values kept).
            requested={{
              quality: pjlQuality(advanced?.pdl, params?.quality),
              gloss_enhancer: params?.gloss === 'image' ? 'FULLPAGE' : 'OFF',
              max_detail: backendMaxDetail(advanced),
              extra_passes: backendExtraPasses(advanced),
              rendermode: advanced?.renderMode === 'Niveaux de gris' ? 'GRAYSCALE' : 'COLOR',
            }}
            disabled={dimAll}/>
        )}

        <div className="h-6"/>
      </div>

      <PrintButton state={state} printJob={printJob} geomStale={geomStale} onPrint={onPrint} onCancel={onCancel}/>
    </aside>
  );
}
