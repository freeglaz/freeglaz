import { useEffect, useState } from 'react';
import { subscribePrintJob } from '../api/client.js';
import { stepOf, measuredFraction } from '../lib/printProgress.js';

/**
 * Subscribes to a job's SSE stream. `jobId` null → no-op (idle).
 * `step` is the worker's step, `fraction` its measured progress (null when the step
 * measures nothing), `startedAt` when the job was started (elapsed time).
 * @param {string|null} jobId
 */
export function usePrintJob(jobId) {
  const [progress, setProgress] = useState(0);
  const [state,    setState]    = useState('idle');
  const [error,    setError]    = useState(null);
  const [step,     setStep]     = useState(null);
  const [fraction, setFraction] = useState(null);
  const [startedAt, setStartedAt] = useState(null);
  const [errorCode, setErrorCode] = useState(null);   // a coded refusal, translated by App
  const [errorParams, setErrorParams] = useState(null); // its figures (sizes, folder)
  useEffect(() => {
    // Reset on every jobId change (incl. a new job after a failed one).
    setProgress(0); setState('idle'); setError(null); setStep(null); setFraction(null);
    setErrorCode(null); setErrorParams(null);
    setStartedAt(jobId ? Date.now() : null);
    if (!jobId) return;
    const sub = subscribePrintJob(jobId, (ev) => {
      setProgress(ev.progress ?? 0);
      const s = stepOf(ev);
      if (s) { setStep(s); setFraction(measuredFraction(ev)); }
      setState(ev.state ?? 'unknown');
      // On failure, keep the backend reason (message, else the error code)
      // so the UI can show WHY the print failed instead of resetting silently.
      if (ev.state === 'failed') {
        setError(ev.message || ev.data?.code || null);
        setErrorCode(ev.data?.message_code || null);
        setErrorParams(ev.data?.message_params || null);
      }
    });
    return () => sub.close();
  }, [jobId]);
  return { progress, state, error, errorCode, errorParams, step, fraction, startedAt };
}
