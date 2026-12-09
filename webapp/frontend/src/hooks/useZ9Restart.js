// Restart advised on a DesignJet Z9 after a SOL print (GET /api/printers/z9-restart), and the
// remote restart freeglaz can run. A firmware defect: after a print in a SOL session, the next
// job stops on a printer error until the Z9 restarts. Nothing is blocked: this only informs and
// offers the restart. Read on mount, then every minute, every few seconds while a restart runs.
// The answer is given as this view shows it (followedView): only a restart it followed.
import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import * as api from '../api/client.js';
import { followedView, restartRunning } from '../lib/z9Restart.js';

const IDLE_MS = 60_000;
const RESTARTING_MS = 4_000;

export function useZ9Restart({ enabled = true } = {}) {
  const [raw, setRaw] = useState(null);                   // {applies, advised, admin_password, restart}
  const [followed, setFollowed] = useState(() => new Set());   // ids of the restarts followed here
  const [actionError, setActionError] = useState(null);   // {code, message} of a refused action
  const [acting, setActing] = useState(false);
  const timer = useRef(null);
  const tickRef = useRef(null);
  const follow = useCallback((id) => {
    if (id) setFollowed((s) => (s.has(id) ? s : new Set(s).add(id)));
  }, []);

  useEffect(() => {
    if (!enabled) return undefined;
    let stop = false;
    // One loop: each reading schedules the next (a reading asked by an action replaces it).
    const tick = async () => {
      const r = await api.getZ9Restart().catch(() => null);
      if (stop) return r;
      if (r) { setRaw(r); if (restartRunning(r)) follow(r.restart.id); }
      clearTimeout(timer.current);
      timer.current = setTimeout(tick, restartRunning(r) ? RESTARTING_MS : IDLE_MS);
      return r;
    };
    tickRef.current = tick;
    tick();
    return () => { stop = true; tickRef.current = null; clearTimeout(timer.current); };
  }, [enabled, follow]);

  const run = useCallback(async (fn) => {
    setActing(true); setActionError(null);
    try { await fn(); } catch (e) {
      setActionError(e?.detail && typeof e.detail === 'object' ? e.detail : { code: null, message: e?.message || '' });
    }
    await tickRef.current?.();
    setActing(false);
  }, []);

  const info = useMemo(() => followedView(raw, followed), [raw, followed]);
  return {
    info, acting, actionError,
    restart: () => run(async () => { follow((await api.startZ9Restart())?.restart?.id); }),
    markRestarted: () => run(() => api.markZ9Restarted()),
  };
}
