import { describe, expect, it } from "vitest";
import { watchContextLoss } from "./glRecovery";

/** A stand-in canvas: events dispatched on it have it as their target. */
class FakeCanvas extends EventTarget {
  readonly tagName = "CANVAS";
}

function setup() {
  const canvas = new FakeCanvas();
  const timers: { fn: () => void; ms: number; id: number }[] = [];
  let id = 0;
  let clock = 0;
  const reloads: number[] = [];
  const logs: string[] = [];
  const stop = watchContextLoss(canvas, {
    reload: () => reloads.push(clock),
    log: (m) => logs.push(m),
    setTimeout: (fn, ms) => (timers.push({ fn, ms, id: ++id }), id),
    clearTimeout: (tid) => {
      const i = timers.findIndex((t) => t.id === tid);
      if (i >= 0) timers.splice(i, 1);
    },
    now: () => clock,
  });
  const lose = () => {
    const e = new Event("webglcontextlost", { cancelable: true });
    canvas.dispatchEvent(e);
    return e;
  };
  const restore = () => canvas.dispatchEvent(new Event("webglcontextrestored"));
  const fire = () => timers.splice(0).forEach((t) => t.fn());
  return { lose, restore, fire, timers, reloads, logs, stop, tick: (ms: number) => (clock += ms) };
}

describe("watchContextLoss", () => {
  it("prevents the default and reloads once the context is restored", () => {
    const s = setup();
    const e = s.lose();
    expect(e.defaultPrevented).toBe(true); // otherwise the browser never restores it
    expect(s.reloads).toEqual([]);
    s.restore();
    expect(s.reloads).toHaveLength(1);
    expect(s.timers).toHaveLength(0); // the fallback reload was cancelled
  });

  it("reloads anyway when no restore comes", () => {
    const s = setup();
    s.lose();
    expect(s.timers[0].ms).toBe(1500);
    s.fire();
    expect(s.reloads).toHaveLength(1);
    expect(s.logs.at(-1)).toContain("not restored");
  });

  it("backs off when losses keep coming", () => {
    const s = setup();
    s.lose();
    s.fire();
    s.tick(5_000);
    s.lose();
    expect(s.timers[0].ms).toBe(2_000);
    s.restore(); // a quick restore doesn't skip the back-off
    expect(s.reloads).toHaveLength(1);
    s.fire();
    s.tick(5_000);
    s.lose();
    expect(s.timers[0].ms).toBe(4_000);
    s.fire();
    s.tick(120_000); // a quiet spell resets it
    s.lose();
    expect(s.timers[0].ms).toBe(1500);
  });

  it("does nothing once disposed", () => {
    const s = setup();
    s.stop();
    s.lose();
    expect(s.timers).toHaveLength(0);
  });
});
