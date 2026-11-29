import { describe, expect, it } from "vitest";
import { live2dRenderResolution } from "./renderResolution";

describe("live2dRenderResolution", () => {
  it("keeps full resolution while active", () => {
    expect(live2dRenderResolution(2, false)).toBe(2);
    expect(live2dRenderResolution(1, false)).toBe(1);
  });

  it("caps 2x displays at 1.5x while idle", () => {
    expect(live2dRenderResolution(2, true)).toBe(1.5);
  });

  it("does not reduce displays already at or below 1.5x", () => {
    expect(live2dRenderResolution(1, true)).toBe(1);
    expect(live2dRenderResolution(1.5, true)).toBe(1.5);
  });
});
