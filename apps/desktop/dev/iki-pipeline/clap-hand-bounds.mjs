// Validation helpers for clap-hand.mjs. Kept separate so they can be tested without sharp
// or an Iki checkout.

/** Validate the wrist row: a non-negative integer that leaves at least one hand row. */
export function parseStartRow(startS, height) {
  if (startS === undefined || startS === null || String(startS).trim() === "" || !Number.isInteger(Number(startS)) || Number(startS) < 0) {
    throw new Error(`Invalid startRow ${JSON.stringify(startS)}: expected a non-negative integer.`);
  }
  const start = Number(startS);
  if (!Number.isInteger(height) || height <= 0) {
    throw new Error(`Invalid image height ${JSON.stringify(height)}: expected a positive integer.`);
  }
  if (height - start - 3 < 1) {
    throw new Error(
      `Invalid startRow ${start}: image height ${height} leaves no hand rows below (require height - startRow - 3 >= 1).`
    );
  }
  return start;
}

/** Measure the opaque bounding box of an RGBA image, rejecting an all-transparent source. */
export function measureOpaqueBounds(data, width, height, threshold = 16) {
  if (!Number.isInteger(width) || width <= 0 || !Number.isInteger(height) || height <= 0) {
    throw new Error(`Invalid source image size ${width}x${height}: expected positive integers.`);
  }
  if (!data || data.length < width * height * 4) {
    throw new Error(`Invalid source image data: expected ${width * height * 4} RGBA bytes.`);
  }
  let x0 = width, y0 = height, x1 = -1, y1 = -1;
  for (let y = 0; y < height; y++) for (let x = 0; x < width; x++) {
    if (data[(y * width + x) * 4 + 3] > threshold) {
      x0 = Math.min(x0, x); x1 = Math.max(x1, x);
      y0 = Math.min(y0, y); y1 = Math.max(y1, y);
    }
  }
  if (x1 < x0 || y1 < y0) {
    throw new Error("Source image has no opaque pixels; refusing to crop a transparent hand.");
  }
  return { x0, y0, x1, y1, width: x1 - x0 + 1, height: y1 - y0 + 1 };
}

/** Reject zero or negative crop dimensions before allocating or resizing a hand bitmap. */
export function validateHandBounds(width, height, label = "clap-hand") {
  if (!Number.isFinite(width) || !Number.isFinite(height) || width <= 0 || height <= 0) {
    throw new Error(`Invalid ${label} bounds ${width}x${height}: width and height must be positive.`);
  }
  return { width, height };
}
