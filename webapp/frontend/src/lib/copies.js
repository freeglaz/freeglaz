// Copies (lot 186, freeglaz note 197 §B): one job, one PRN, one transmission; the printer
// makes the copies (COPIES = N, PAGECOPIES = 1). What the interface tells apart:
// - copies asked for (the job's, and the queue's RequestedCopies);
// - copies and sheets the printer reports (job statistics), after the print;
// - paper estimated for N copies, before the print (never a measure);
// - paper the printer reports, after the print (whether it covers every copy is not
//   established).

/** Text key and values of the paper estimate under the copies stepper, or null for one
 * copy, no estimate, or an estimate made for another number of copies (stale preview). */
export function copiesEstimate(info, copies, lang) {
  if (!info || !(copies > 1) || info.requested !== copies) return null;
  const nf = new Intl.NumberFormat(lang, { maximumFractionDigits: 1 });
  const m = new Intl.NumberFormat(lang, { maximumFractionDigits: 2 });
  if (info.kind === 'roll') {
    return { key: 'print.copies_estimate_roll',
      params: { n: copies, per: nf.format(info.per_copy_mm), total: m.format(info.total_mm / 1000) } };
  }
  if (info.kind === 'sheets') {
    return { key: 'print.copies_estimate_sheets',
      params: { n: copies, w: nf.format(info.sheet_mm[0]), h: nf.format(info.sheet_mm[1]) } };
  }
  return null;
}

/** The copies line of a job in the queue: asked for, reported printed, sheets reported.
 * Null for an ordinary one-copy job whose report agrees (nothing to tell apart). */
export function copiesLine(job) {
  const requested = job?.copies_requested ?? null;
  const reported = job?.recorded_mode?.copies ?? null;
  const sheets = job?.recorded_mode?.sheets ?? null;
  const plain = (requested ?? 1) === 1 && (reported == null || reported === 1)
    && (sheets == null || sheets === 1);
  if (plain) return null;
  return { requested, reported, sheets };
}
