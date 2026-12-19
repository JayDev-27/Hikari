import { describe, expect, it } from "vitest";
import { measureOpaqueBounds, parseStartRow, validateHandBounds } from "./clap-hand-bounds.mjs";

function paint(data, width, x, y, alpha) {
  const i = (y * width + x) * 4;
  data[i] = 220; data[i + 1] = 190; data[i + 2] = 180; data[i + 3] = alpha;
}

describe("clap-hand bounds validation", () => {
  it("rejects an all-transparent source instead of returning negative bounds", () => {
    const data = Buffer.alloc(6 * 5 * 4);
    expect(() => measureOpaqueBounds(data, 6, 5)).toThrow(/no opaque pixels/i);
  });

  it("ignores near-transparent pixels at or below the alpha threshold", () => {
    const width = 6, height = 5;
    const data = Buffer.alloc(width * height * 4);
    paint(data, width, 0, 0, 16);
    paint(data, width, 2, 1, 200);
    paint(data, width, 4, 3, 255);
    expect(measureOpaqueBounds(data, width, height)).toEqual({
      x0: 2, y0: 1, x1: 4, y1: 3, width: 3, height: 3,
    });
  });

  it("rejects invalid source sizes and truncated buffers", () => {
    expect(() => measureOpaqueBounds(Buffer.alloc(0), 0, 4)).toThrow(/source image size/i);
    expect(() => measureOpaqueBounds(Buffer.alloc(8), 4, 4)).toThrow(/source image data/i);
  });

  it("rejects zero or negative hand dimensions", () => {
    expect(() => validateHandBounds(0, 10)).toThrow(/must be positive/i);
    expect(() => validateHandBounds(10, -1)).toThrow(/must be positive/i);
    expect(() => validateHandBounds(Number.NaN, 10)).toThrow(/must be positive/i);
    expect(validateHandBounds(4, 3)).toEqual({ width: 4, height: 3 });
  });

  it.each(["abc", "", "12.5", "-1", "Infinity", "NaN", undefined])("rejects invalid startRow %p", (value) => {
    expect(() => parseStartRow(value, 1200)).toThrow(/invalid startRow/i);
  });

  it("requires at least one hand row below startRow", () => {
    expect(parseStartRow("6", 10)).toBe(6);
    expect(() => parseStartRow("7", 10)).toThrow(/height - startRow - 3 >= 1/);
    expect(() => parseStartRow("100", 10)).toThrow(/height - startRow - 3 >= 1/);
  });

  it("rejects invalid model heights", () => {
    expect(() => parseStartRow("10", 0)).toThrow(/image height/i);
    expect(() => parseStartRow("10", "1200")).toThrow(/image height/i);
  });
});
