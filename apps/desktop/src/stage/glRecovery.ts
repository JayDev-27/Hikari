/**
 * Recover the stage when WebKit drops its WebGL context.
 *
 * Under GPU memory pressure (Ollama, Kokoro and Hima-ASR all use Metal on the same unified memory) WebKit can lose the
 * stage's WebGL context. Nothing handled that: the Live2D renderer threw on its next frame ("null is not an object
 * (evaluating 'this._lastColorMask[0]')") and the stage stayed broken, showing as an opaque white box until relaunch.
 *
 * `watchContextLoss` listens (capture phase: the event doesn't bubble) on the stage host for any canvas losing its
 * context. It calls `preventDefault()` so the browser may restore it, then asks for a reload of the character: on
 * `webglcontextrestored`, or after `waitMs` if no restore comes. Reloads back off (2 s, 4 s, 8 s … capped at 60 s) when
 * losses keep happening within a minute of each other, so a GPU in trouble isn't hammered.
 */
export interface GlRecoveryOptions {
  reload: () => void;
  waitMs?: number;
  log?: (msg: string) => void;
  setTimeout?: (fn: () => void, ms: number) => number;
  clearTimeout?: (id: number) => void;
  now?: () => number;
}

const isCanvas = (t: EventTarget | null) => (t as { tagName?: string } | null)?.tagName === "CANVAS";

export function watchContextLoss(host: EventTarget, opts: GlRecoveryOptions): () => void {
  const wait = opts.waitMs ?? 1500;
  const log = opts.log ?? ((m: string) => console.warn(m));
  const later = opts.setTimeout ?? ((fn, ms) => window.setTimeout(fn, ms));
  const cancel = opts.clearTimeout ?? ((id) => window.clearTimeout(id));
  const now = opts.now ?? (() => performance.now());
  let timer: number | null = null;
  let lastLoss = -Infinity;
  let streak = 0;

  const reload = (why: string) => {
    if (timer !== null) cancel(timer);
    timer = null;
    log(`[stage] WebGL context ${why}: reloading the character`);
    opts.reload();
  };

  const onLost = (e: Event) => {
    if (!isCanvas(e.target)) return;
    e.preventDefault(); // lets the browser fire webglcontextrestored
    const t = now();
    streak = t - lastLoss < 60_000 ? streak + 1 : 0;
    lastLoss = t;
    const delay = streak === 0 ? wait : Math.min(60_000, 1000 * 2 ** streak);
    log(`[stage] WebGL context lost (${streak + 1} in a row); reloading in ${Math.round(delay / 1000)} s if not restored`);
    if (timer !== null) cancel(timer);
    timer = later(() => reload("not restored"), delay);
  };
  const onRestored = (e: Event) => {
    if (!isCanvas(e.target) || timer === null) return;
    if (streak > 0) return; // backing off: keep the scheduled reload
    reload("restored");
  };

  host.addEventListener("webglcontextlost", onLost, { capture: true });
  host.addEventListener("webglcontextrestored", onRestored, { capture: true });
  return () => {
    host.removeEventListener("webglcontextlost", onLost, { capture: true });
    host.removeEventListener("webglcontextrestored", onRestored, { capture: true });
    if (timer !== null) cancel(timer);
  };
}
