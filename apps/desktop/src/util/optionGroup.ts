import { useRef } from "react";

/**
 * A group of options that is one Tab stop: the arrow keys, Home and End move between
 * the options, and disabled ones are skipped. The keys a group does not use come back
 * as `null`, so the caller can leave the event alone.
 */
export function optionKeyTarget(
  key: string,
  index: number,
  count: number,
  disabled: (index: number) => boolean = () => false,
): number | null {
  if (count <= 0) return null;
  if (key === "Home" || key === "End") {
    const order = Array.from({ length: count }, (_, i) => (key === "Home" ? i : count - 1 - i));
    const first = order.find((i) => !disabled(i));
    return first ?? null;
  }
  const step = key === "ArrowRight" || key === "ArrowDown" ? 1 : key === "ArrowLeft" || key === "ArrowUp" ? -1 : 0;
  if (!step) return null;
  for (let n = 1; n <= count; n++) {
    const to = (((index + step * n) % count) + count) % count;
    if (!disabled(to)) return to;
  }
  return null;
}

/** Only an unmodified key moves a group: Alt+ArrowLeft is a browser shortcut, not a selection. */
export function isPlainOptionKey(event: {
  altKey?: boolean;
  ctrlKey?: boolean;
  metaKey?: boolean;
  shiftKey?: boolean;
}): boolean {
  return !event.altKey && !event.ctrlKey && !event.metaKey && !event.shiftKey;
}

/**
 * Where an arrow press starts from: the option that has focus, because Tab can land on one
 * that is not selected yet, and `selected` is -1 until something is chosen.
 */
export function optionStartIndex(focused: number, selected: number): number {
  return focused >= 0 ? focused : selected;
}

/**
 * Wires `optionKeyTarget` to a group: it keeps one option in the Tab order, moves focus
 * and selects as the keys are pressed. `selected` may be -1 while nothing is chosen.
 */
export function useOptionGroup(
  count: number,
  selected: number,
  onSelect: (index: number) => void,
  disabled: (index: number) => boolean = () => false,
) {
  const refs = useRef<(HTMLElement | null)[]>([]);
  const onKeyDown = (event: React.KeyboardEvent) => {
    if (!isPlainOptionKey(event)) return;
    const focused = refs.current.findIndex((el) => el !== null && el === event.target);
    const to = optionKeyTarget(event.key, optionStartIndex(focused, selected), count, disabled);
    if (to === null) return;
    event.preventDefault();
    refs.current[to]?.focus();
    onSelect(to);
  };
  /** The option a Tab press lands on: the selected one, or the first that can take focus. */
  const tabIndex = (index: number) =>
    index === (selected >= 0 ? selected : Array.from({ length: count }, (_, i) => i).find((i) => !disabled(i))) ? 0 : -1;
  const ref = (index: number) => (el: HTMLElement | null) => {
    refs.current[index] = el;
  };
  return { onKeyDown, tabIndex, ref };
}
