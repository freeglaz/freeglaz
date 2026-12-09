// Restart advised on a DesignJet Z9 after a SOL print (GET /api/printers/z9-restart), and the
// remote restart freeglaz can run. A firmware defect: after a print in a SOL session, the next
// job stops on a printer error until the Z9 restarts. Nothing is blocked: this only informs and
// offers the restart. Read on mount, then every minute, every few seconds while a restart runs.
import { useCallback, useEffect, useRef, useState } from 'react';
import * as api from '../api/client.js';
import { restartRunning } from '../lib/z9Restart.js';

const IDLE_MS = 60_000;
const RESTARTING_MS = 4_000;

export function useZ9Restart({ enabled = true } = {}) {
  const [info, setInfo] = useState(null);                 // {applies, advised, admin_password, restart}
  const [actionError, setActionError] = useState(null);   // {code, message} of a refused action
  const [acting, setActing] = useState(false);
  const timer = useRef(null);
  const tickRef = useRef(null);

  useEffect(() => {
    if (!enabled) return undefined;
    let stop = false;
    // One loop: each reading schedules the next (a reading asked by an action replaces it).
    const tick = async () => {
      const r = await api.getZ9Restart().catch(() => null);
      if (stop) return r;
      if (r) setInfo(r);
      clearTimeout(timer.current);
      timer.current = setTimeout(tick, restartRunning(r) ? RESTARTING_MS : IDLE_MS);
      return r;
    };
    tickRef.current = tick;
    tick();
    return () => { stop = true; tickRef.current = null; clearTimeout(timer.current); };
  }, [enabled]);

  const run = useCallback(async (fn) => {
    setActing(true); setActionError(null);
    try { await fn(); } catch (e) {
      setActionError(e?.detail && typeof e.detail === 'object' ? e.detail : { code: null, message: e?.message || '' });
    }
    await tickRef.current?.();
    setActing(false);
  }, []);

  return {
    info, acting, actionError,
    restart: () => run(() => api.startZ9Restart()),
    markRestarted: () => run(() => api.markZ9Restarted()),
  };
}
