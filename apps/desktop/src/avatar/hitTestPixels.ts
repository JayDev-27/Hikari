export const HIT_TEST_BLOCK_SIZE = 7;
export const HIT_TEST_RADIUS = 3;
export const HIT_ALPHA_THRESHOLD = 24;

export interface HitTestRegion {
  x: number;
  y: number;
  width: number;
  height: number;
  centerX: number;
  centerY: number;
}

export function getHitTestRegion(
  px: number,
  py: number,
  framebufferWidth: number,
  framebufferHeight: number,
): HitTestRegion | null {
  if (
    !Number.isFinite(px) ||
    !Number.isFinite(py) ||
    px < 0 ||
    py < 0 ||
    px >= framebufferWidth ||
    py >= framebufferHeight ||
    framebufferWidth <= 0 ||
    framebufferHeight <= 0
  ) {
    return null;
  }

  const x = Math.max(0, Math.min(px - HIT_TEST_RADIUS, framebufferWidth - HIT_TEST_BLOCK_SIZE));
  const y = Math.max(0, Math.min(py - HIT_TEST_RADIUS, framebufferHeight - HIT_TEST_BLOCK_SIZE));

  const width = Math.min(HIT_TEST_BLOCK_SIZE, framebufferWidth - x);
  const height = Math.min(HIT_TEST_BLOCK_SIZE, framebufferHeight - y);

  return { x, y, width, height, centerX: px, centerY: py };
}

export function hasHitPixel(
  pixels: Uint8Array,
  region: HitTestRegion,
  threshold = HIT_ALPHA_THRESHOLD,
): boolean {
  const offsets = [[0, 0], [3, 0], [-3, 0], [0, 3], [0, -3]];

  return offsets.some(([dx, dy]) => {
    const x = region.centerX + dx - region.x;
    const y = region.centerY + dy - region.y;

    if (x < 0 || y < 0 || x >= region.width || y >= region.height) {
      return false;
    }

    return pixels[(y * region.width + x) * 4 + 3] > threshold;
  });
}
