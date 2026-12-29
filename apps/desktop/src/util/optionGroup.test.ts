import { describe, expect, it } from "vitest";
import { isPlainOptionKey, optionKeyTarget, optionStartIndex } from "./optionGroup";

describe("optionKeyTarget", () => {
  it("moves forward and backward with the arrow keys", () => {
    expect(optionKeyTarget("ArrowRight", 0, 3)).toBe(1);
    expect(optionKeyTarget("ArrowDown", 0, 3)).toBe(1);
    expect(optionKeyTarget("ArrowLeft", 2, 3)).toBe(1);
    expect(optionKeyTarget("ArrowUp", 2, 3)).toBe(1);
  });

  it("wraps at both ends", () => {
    expect(optionKeyTarget("ArrowRight", 2, 3)).toBe(0);
    expect(optionKeyTarget("ArrowLeft", 0, 3)).toBe(2);
  });

  it("jumps to the first and last option with Home and End", () => {
    expect(optionKeyTarget("Home", 2, 3)).toBe(0);
    expect(optionKeyTarget("End", 0, 3)).toBe(2);
  });

  it("skips disabled options", () => {
    const disabled = (i: number) => i === 1;
    expect(optionKeyTarget("ArrowRight", 0, 3, disabled)).toBe(2);
    expect(optionKeyTarget("ArrowLeft", 2, 3, disabled)).toBe(0);
    expect(optionKeyTarget("Home", 2, 3, disabled)).toBe(0);
    expect(optionKeyTarget("End", 0, 3, (i) => i === 2)).toBe(1);
  });

  it("stays put when every other option is disabled", () => {
    expect(optionKeyTarget("ArrowRight", 0, 3, (i) => i !== 0)).toBe(0);
  });

  it("leaves the keys the group does not use alone", () => {
    for (const key of ["Tab", "Enter", " ", "a", "Escape", "PageDown"]) {
      expect(optionKeyTarget(key, 0, 3)).toBeNull();
    }
  });

  it("has nothing to move to in an empty group", () => {
    expect(optionKeyTarget("ArrowRight", 0, 0)).toBeNull();
    expect(optionKeyTarget("Home", 0, 0)).toBeNull();
  });

  it("takes the first option when nothing is selected yet", () => {
    expect(optionKeyTarget("ArrowRight", -1, 3)).toBe(0);
    expect(optionKeyTarget("ArrowLeft", -1, 3)).toBe(1);
  });
});

describe("isPlainOptionKey", () => {
  it("lets an unmodified key through", () => {
    expect(isPlainOptionKey({})).toBe(true);
  });

  it("leaves a modified key alone, so a browser shortcut keeps its meaning", () => {
    expect(isPlainOptionKey({ altKey: true })).toBe(false);
    expect(isPlainOptionKey({ ctrlKey: true })).toBe(false);
    expect(isPlainOptionKey({ metaKey: true })).toBe(false);
    expect(isPlainOptionKey({ shiftKey: true })).toBe(false);
  });
});

describe("optionStartIndex", () => {
  it("starts from the focused option, which Tab can reach while nothing is selected", () => {
    expect(optionStartIndex(0, -1)).toBe(0);
    expect(optionStartIndex(1, 0)).toBe(1);
  });

  it("falls back to the selected option when nothing has focus", () => {
    expect(optionStartIndex(-1, 2)).toBe(2);
    expect(optionStartIndex(-1, -1)).toBe(-1);
  });
});
