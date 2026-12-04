/**
 * PCL3GUI 16 -> 8-bit reduction methods, mirrored from lib/z9_client/quantize.py (METHODS).
 * Display order; 'round' is the default and keeps the historical behaviour.
 */
export const QUANTIZATION_METHODS = ['round', 'bluenoise', 'ostromoukhov', 'bluenoise_tri'];
export const DEFAULT_QUANTIZATION = 'round';

/** Value sent to the backend: the chosen method on the PCL3GUI path, the default otherwise
 * (the PDF path sends 16 bits and ignores it). An unknown value is sent as it is: the
 * backend refuses it, nothing replaces it silently. */
export function backendQuantization(advanced) {
  if (advanced?.pdl !== 'PCL3GUI') return DEFAULT_QUANTIZATION;
  return advanced.quantization || DEFAULT_QUANTIZATION;
}

/** The reduction control on the PCL3GUI path (note 198): 'active' for a 16-bit source (and
 * before the first preview, when the depth is not known yet), 'not_needed' for an 8-bit
 * source, which is sent as it is: the control is then shown disabled and the chosen method
 * is kept, neither applied nor changed. 'hidden' on the PDF path, which keeps 16 bits. */
export function quantizationState(pdl, sourceBits) {
  if (pdl !== 'PCL3GUI') return 'hidden';
  return sourceBits != null && sourceBits !== 16 ? 'not_needed' : 'active';
}
