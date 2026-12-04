import { useEffect, useState } from 'react';
import { safeLocalGet, safeLocalSet } from '../lib/safeLocalStorage.js';

/**
 * The print engine (page description language) chosen in Settings: 'PDF' (default, and the
 * value of every existing installation) or 'PCL3GUI' (experimental). Stored in this browser
 * like the other Settings (useShowConvertTab, usePcl3guiZ9Pro). One choice for every printer:
 * each print sends it explicitly (PrintParams.pdl, PrintChartBody.pdl) and the backend checks
 * it against the printer it prints on, refusing what it cannot print, never replacing it.
 * Applies to the Print tab and to the charts of the external-instrument profiling workflow.
 */
const STORAGE_KEY = 'freeglaz.printEngine';
export const PRINT_ENGINES = ['PDF', 'PCL3GUI'];

export function getStoredPrintEngine() {
  return safeLocalGet(STORAGE_KEY) === 'PCL3GUI' ? 'PCL3GUI' : 'PDF';   // default PDF
}

export function usePrintEngine() {
  const [engine, setEngine] = useState(getStoredPrintEngine);
  useEffect(() => { safeLocalSet(STORAGE_KEY, engine === 'PCL3GUI' ? 'PCL3GUI' : 'PDF'); }, [engine]);
  return { printEngine: engine, setPrintEngine: setEngine };
}
