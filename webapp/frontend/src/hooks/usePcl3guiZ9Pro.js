import { useEffect, useState } from 'react';
import { safeLocalGet, safeLocalSet } from '../lib/safeLocalStorage.js';

/**
 * Experimental opt-in: the PCL3GUI path on a Z9 Pro (roll, Gloss Enhancer OFF only;
 * freeglaz note 200). Off by default, stored in this browser like the Convert tab
 * (useShowConvertTab). Sent with every preview and print as PrintParams.pcl3gui_z9pro;
 * the backend ignores it on any printer that is not identified as a Z9 Pro.
 */
const STORAGE_KEY = 'freeglaz.pcl3guiZ9Pro';

export function getStoredPcl3guiZ9Pro() {
  return safeLocalGet(STORAGE_KEY) === '1';   // default false (off)
}

export function usePcl3guiZ9Pro() {
  const [on, setOn] = useState(getStoredPcl3guiZ9Pro);
  useEffect(() => { safeLocalSet(STORAGE_KEY, on ? '1' : '0'); }, [on]);
  return { pcl3guiZ9Pro: on, setPcl3guiZ9Pro: setOn };
}
