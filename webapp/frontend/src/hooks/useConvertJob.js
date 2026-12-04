import { useCallback, useEffect, useRef, useState } from 'react';
import { startConvertJob, getConvertJob, cancelConvertJob } from '../api/client.js';

const POLL_MS = 400;
const TERMINAL = new Set(['done', 'error', 'cancelled']);

/**
 * A conversion job, followed by polling (note 198, P7). `job` is the backend's snapshot
 * (status, steps, step, fraction, elapsed_s, error, result) or null; `start` resolves
 * with the final snapshot; `cancel` asks the job to stop (it reads "cancelled" only once
 * stopped).
 */
export function useConvertJob() {
  const [job, setJob] = useState(null);
  const alive = useRef(true);
  useEffect(() => () => { alive.current = false; }, []);

  const start = useCallback(async (body) => {
    let snap = await startConvertJob(body);
    if (alive.current) setJob(snap);
    while (!TERMINAL.has(snap.status)) {
      await new Promise((r) => setTimeout(r, POLL_MS));
      snap = await getConvertJob(snap.job_id);
      if (alive.current) setJob(snap);
    }
    return snap;
  }, []);

  const cancel = useCallback(async () => {
    if (!job || TERMINAL.has(job.status)) return;
    const snap = await cancelConvertJob(job.job_id);
    if (alive.current) setJob(snap);
  }, [job]);

  const reset = useCallback(() => setJob(null), []);
  return { job, start, cancel, reset };
}
