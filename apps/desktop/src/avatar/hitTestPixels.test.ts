import { describe, expect, it } from "vitest";
import { getHitTestRegion, hasHitPixel } from "./hitTestPixels";

describe("getHitTestRegion", () => {
  it("creates a 7x7 region around the pointer", () => {
    expect(getHitTestRegion(50, 50, 100, 100)).toEqual({
      x: 47, y: 47, width: 7, height: 7, centerX: 50, centerY: 50,
    });
  });

  it("clips the region at framebuffer edges", () => {
    expect(getHitTestRegion(0, 0, 100, 100)).toEqual({
      x: 0, y: 0, width: 7, height: 7, centerX: 0, centerY: 0,
    });
  });

  it("handles framebuffers smaller than the region", () => {
    expect(getHitTestRegion(1, 1, 3, 3)).toEqual({
      x: 0, y: 0, width: 3, height: 3, centerX: 1, centerY: 1,
    });
  });

  it("returns null for out-of-bounds pointers", () => {
    expect(getHitTestRegion(-1, 0, 100, 100)).toBeNull();
    expect(getHitTestRegion(100, 0, 100, 100)).toBeNull();
    expect(getHitTestRegion(0, 100, 100, 100)).toBeNull();
  });
});

describe("hasHitPixel", () => {
  const region = getHitTestRegion(10, 10, 100, 100)!;

  it("detects the center pixel", () => {
    const pixels = new Uint8Array(7 * 7 * 4);
    pixels[(3 * 7 + 3) * 4 + 3] = 255;
    expect(hasHitPixel(pixels, region)).toBe(true);
  });

  it("detects each pixel in the original cross", () => {
    for (const [dx, dy] of [[3, 0], [-3, 0], [0, 3], [0, -3]]) {
      const pixels = new Uint8Array(7 * 7 * 4);
      pixels[((3 + dy) * 7 + (3 + dx)) * 4 + 3] = 255;
      expect(hasHitPixel(pixels, region)).toBe(true);
    }
  });

  it("does not count alpha values of 24 or less", () => {
    const pixels = new Uint8Array(7 * 7 * 4);
    pixels[(3 * 7 + 3) * 4 + 3] = 24;
    expect(hasHitPixel(pixels, region)).toBe(false);
  });

  it("ignores diagonal pixels", () => {
    const pixels = new Uint8Array(7 * 7 * 4);
    pixels[(2 * 7 + 2) * 4 + 3] = 255;
    expect(hasHitPixel(pixels, region)).toBe(false);
  });
});
