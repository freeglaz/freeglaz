import { useTranslation } from 'react-i18next';
import { AlertTriangle } from 'lucide-react';
import Select from '../ui/Select.jsx';

/**
 * Settings control: the print engine for the Print tab and the external-instrument charts.
 * Controlled (value + onChange from App, the single source of truth).
 */
export default function PrintEngineSetting({ value = 'PDF', onChange }) {
  const { t } = useTranslation();
  return (
    <div className="space-y-2" data-testid="print-engine-setting">
      <div className="flex items-center justify-between gap-4">
        <span className="text-xs2 font-medium text-text-strong">{t('print.advanced_pdl')}</span>
        <Select value={value} onChange={onChange}
                options={[
                  { value: 'PDF', label: t('print.advanced_pdl_pdf') },
                  { value: 'PCL3GUI', label: t('print.advanced_pdl_pcl3gui') },
                ]}/>
      </div>
      <p className="text-tiny text-text-faint">{t('settings.print_engine_hint')}</p>
      {value === 'PCL3GUI' && (
        <div className="flex items-start gap-1.5 text-xs2 text-warn">
          <AlertTriangle size={13} className="mt-0.5 flex-shrink-0" aria-hidden="true"/>
          <span>{t('settings.print_engine_pcl3gui_status')}</span>
        </div>
      )}
    </div>
  );
}
