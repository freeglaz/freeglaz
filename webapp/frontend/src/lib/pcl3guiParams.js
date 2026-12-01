/**
 * Print parameters around the PCL3GUI path (lot 187, freeglaz notes 194-195).
 *
 * Max Detail is one switch for both print paths, on by default as on the PDF path, and
 * independent of the file's resolution: a 1200 ppi file does not force it, and it does
 * not require a 1200 ppi file. The user's choice is sent as it is, qualified combination
 * or not; the preview says which.
 */

/** Max Detail sent to the backend: the user's switch, whatever the print path. */
export function backendMaxDetail(advanced) {
  return advanced?.maxDetail ? 'ON' : 'OFF';
}
