import { useEffect, useState } from 'react';
import { safeLocalGet, safeLocalRemove, safeLocalSet } from '../lib/safeLocalStorage.js';

/**
 * The print engine (page description language) chosen in Settings: 'PDF' (default, and the
 * value of every existing installation) or 'PCL3GUI' (experimental). Stored in this browser
 * like the other Settings (useShowConvertTab). One choice for every printer, the Z9 Pro included:
 * each print sends it explicitly (PrintParams.pdl, PrintChartBody.pdl) and the backend checks
 * it against the printer it prints on, refusing what it cannot print, never replacing it.
 * Applies to the Print tab and to the charts of the external-instrument profiling workflow.
 */
const STORAGE_KEY = 'freeglaz.printEngine';
// The Z9 Pro opt-in of 0.1.17-rc.4 (Settings → Experimental), removed since: this choice is the
// only one. Its stored value is forgotten once, nothing reads it.
const REMOVED_KEYS = ['freeglaz.pcl3guiZ9Pro'];
export const PRINT_ENGINES = ['PDF', 'PCL3GUI'];

export function getStoredPrintEngine() {
  return safeLocalGet(STORAGE_KEY) === 'PCL3GUI' ? 'PCL3GUI' : 'PDF';   // default PDF
}

export function usePrintEngine() {
  const [engine, setEngine] = useState(getStoredPrintEngine);
  useEffect(() => { REMOVED_KEYS.forEach(safeLocalRemove); }, []);
  useEffect(() => { safeLocalSet(STORAGE_KEY, engine === 'PCL3GUI' ? 'PCL3GUI' : 'PDF'); }, [engine]);
  return { printEngine: engine, setPrintEngine: setEngine };
}
