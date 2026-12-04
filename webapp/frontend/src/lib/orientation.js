// Orientation of the image content (lot 186, freeglaz note 197 §A).
//
// Both print paths turn the content with np.rot90(k = orientation / 90): counter-clockwise.
// The interactive preview must show that turn, not the opposite one: in CSS a positive
// angle turns clockwise, so the preview rotates by minus the orientation. The rotate button
// therefore shows a counter-clockwise arrow.

/** CSS transform of the preview image for an orientation of 0, 90, 180 or 270 degrees. */
export function previewRotation(orientation) {
  const o = ((Number(orientation) || 0) % 360 + 360) % 360;
  return o ? `rotate(${-o}deg)` : 'rotate(0deg)';
}

/** The next orientation of the rotate button: one more quarter turn counter-clockwise. */
export function nextOrientation(orientation) {
  return (((Number(orientation) || 0) + 90) % 360 + 360) % 360;
}
