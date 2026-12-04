import { useTranslation } from 'react-i18next';
import { AlertTriangle } from 'lucide-react';
import Toggle from '../ui/Toggle.jsx';

/**
 * Settings control: the experimental PCL3GUI path on a Z9 Pro (off by default). Same
 * layout as ConvertTabSetting; the status line stays visible so the choice is made
 * knowingly.
 */
export default function Pcl3guiZ9ProSetting({ value, onChange }) {
  const { t } = useTranslation();
  return (
    <div className="space-y-2" data-testid="pcl3gui-z9pro-setting">
      <div className="flex items-center justify-between gap-4">
        <span className="text-xs2 font-medium text-text-strong">
          {t('settings.pcl3gui_z9pro_label')}
        </span>
        <Toggle on={value} onChange={onChange}/>
      </div>
      <p className="text-tiny text-text-faint">{t('settings.pcl3gui_z9pro_hint')}</p>
      <div className="flex items-start gap-1.5 text-xs2 text-warn">
        <AlertTriangle size={13} className="mt-0.5 flex-shrink-0" aria-hidden="true"/>
        <span>{t('settings.pcl3gui_z9pro_status')}</span>
      </div>
    </div>
  );
}
