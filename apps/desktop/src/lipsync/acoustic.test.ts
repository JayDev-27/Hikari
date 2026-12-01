import { describe, expect, it } from "vitest";
import { analyzeSync, type FrameSample } from "./avsync";
import { detectOnsets, envelopeFromChunks, fitCtxClock, type EnvelopeSample } from "./acoustic";

/** Flat 1 ms envelope: `rms` during each burst, a quiet floor elsewhere. */
function envelope(onsets: number[], end = 4, rms = 0.1, floor = 0.0005): EnvelopeSample[] {
  const out: EnvelopeSample[] = [];
  for (let t = 0; t < end; t += 0.001) {
    out.push({ t, rms: onsets.some((o) => t >= o && t < o + 0.15) ? rms : floor });
  }
  return out;
}

describe("envelopeFromChunks", () => {
  it("places chunks by their timestamp, not by concatenation order", () => {
    const rate = 48000;
    const samples = new Float32Array(1024).fill(1);
    // A 1024-sample burst at t=1 s, then silence; a deliberate gap must stay silent.
    const env = envelopeFromChunks(
      [
        { t: 1, samples },
        { t: 1.5, samples: new Float32Array(1024) },
      ],
      rate,
      256,
      64,
    );
    const peak = env.reduce((a, b) => (b.rms > a.rms ? b : a));
    expect(peak.rms).toBeCloseTo(1, 3);
    expect(peak.t).toBeGreaterThan(1);
    expect(peak.t).toBeLessThan(1 + 1024 / rate);
    // The gap is represented (no samples were shifted into it).
    expect(env.some((s) => s.t > 1.1 && s.t < 1.4 && s.rms > 0.01)).toBe(false);
  });

  it("returns nothing for an empty capture", () => {
    expect(envelopeFromChunks([], 48000)).toEqual([]);
  });
});

describe("detectOnsets", () => {
  const expected = [1, 1.6, 2.2];

  it("finds each burst's onset near its true time", () => {
    const r = detectOnsets(envelope([1, 1.6, 2.2]), expected);
    expect(r.onsets).toHaveLength(3);
    r.onsets.forEach((t, i) => expect(Math.abs((t ?? 0) - expected[i])).toBeLessThan(0.005));
  });

  it("keeps looking after the nominal time for real output latency", () => {
    const r = detectOnsets(envelope([1.18, 1.78, 2.38]), expected);
    expect(r.onsets.map((t) => Math.round(((t ?? 0) - 0.18) * 1000))).toEqual([1000, 1600, 2200]);
  });

  it("leaves a missed burst null instead of shifting every later burst", () => {
    const r = detectOnsets(envelope([1, 2.2]), expected);
    expect(r.onsets[0]).toBeGreaterThan(0.99);
    expect(r.onsets[1]).toBeNull();
    expect(r.onsets[2]).toBeGreaterThan(2.19);
  });

  it("reports no onsets when the microphone heard only the room", () => {
    const r = detectOnsets(envelope([], 4), expected);
    expect(r.onsets).toEqual([null, null, null]);
    expect(r.peakRms).toBeLessThan(0.002);
  });

  it("adapts the threshold to a loud room", () => {
    const r = detectOnsets(envelope([1, 1.6, 2.2], 4, 0.2, 0.03), expected);
    expect(r.onsets.every((t) => t !== null)).toBe(true);
    expect(r.noiseRms).toBeGreaterThan(0.02);
    expect(r.thresholdRms).toBeGreaterThan(0.1);
  });
});

describe("fitCtxClock", () => {
  it("maps AudioContext seconds onto performance.now() despite sampling noise", () => {
    const pairs = Array.from({ length: 100 }, (_, i) => ({
      ctx: 10 + i * 0.05,
      perf: 7000 + (10 + i * 0.05) * 1000 + (i % 3) - 1,
    }));
    const fit = fitCtxClock(pairs);
    expect(fit.pairs).toBe(100);
    expect(fit.spreadMs).toBeLessThan(1.5);
    expect(fit.toPerf(12.5)).toBeCloseTo(19500, 0);
  });

  it("degrades safely with no pairs", () => {
    const fit = fitCtxClock([]);
    expect(Number.isNaN(fit.toPerf(1))).toBe(true);
  });
});

describe("acoustic offset end to end", () => {
  it("recovers a 30 ms lip lag from a microphone-style onset", () => {
    const expectedCtx = [1, 1.6, 2.2];
    const clock = fitCtxClock([
      { ctx: 0, perf: 5000 },
      { ctx: 4, perf: 9000 },
    ]);
    const heard = expectedCtx.map((t) => t + 0.12); // real output path
    const detected = detectOnsets(envelope(heard), expectedCtx);
    const onsetsPerf = detected.onsets.map((t) => clock.toPerf(t ?? NaN));
    const frames: FrameSample[] = [];
    for (let t = 5000; t < 9000; t += 1000 / 60) {
      const open = heard.some((h) => t >= clock.toPerf(h) + 30 && t < clock.toPerf(h) + 180) ? 1 : 0;
      frames.push({ t, open });
    }
    const r = analyzeSync(onsetsPerf, frames, { searchBeforeMs: 300, windowMs: 300 });
    expect(r.missed).toBe(0);
    expect(r.meanMs).toBeGreaterThanOrEqual(29);
    expect(r.meanMs).toBeLessThan(35);
    expect(r.pass).toBe(true);
  });
});
