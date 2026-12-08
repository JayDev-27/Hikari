/**
 * Acoustic A/V sync measurement (issue #28): turn the microphone's RMS envelope
 * into burst onsets on the AudioContext clock, so the probe can compare what it
 * *hears* with the frame where the mouth opens.
 *
 * The mic is stamped with the AudioWorklet's `currentTime`, i.e. the context's
 * processing clock — the same clock playback is scheduled on, but *not* the same
 * as the output timestamp's presentation clock (that one already includes the
 * device's reported output latency). `fitCtxClock` maps capture times onto
 * `performance.now()`, the clock rendered frames use.
 *
 * Residual bias: WebAudio does not expose the input-path latency (ADC + OS), so
 * a mic-captured onset is slightly *after* the acoustic event. The probe reports
 * the capture path's own latency where the browser knows it, rather than
 * pretending the measurement is perfectly absolute. See `docs/` and DECISIONS.
 */

export interface EnvelopeSample {
  /** AudioContext time (seconds) at the centre of the RMS window. */
  t: number;
  rms: number;
}

export interface AudioChunk {
  /** AudioContext time (seconds) of the chunk's first sample. */
  t: number;
  samples: Float32Array;
}

/**
 * Build a mono RMS envelope from AudioWorklet chunks.
 *
 * Chunks are placed by their own timestamps (not concatenated), so a dropped
 * message leaves silence rather than shifting everything after it. The RMS
 * window is centred on each sample run; a short hop keeps onset timing sharp.
 */
export function envelopeFromChunks(
  chunks: readonly AudioChunk[],
  sampleRate: number,
  windowSamples = 256,
  hopSamples = 64,
): EnvelopeSample[] {
  const ordered = chunks.filter((c) => c.samples.length > 0 && Number.isFinite(c.t)).slice().sort((a, b) => a.t - b.t);
  if (!ordered.length) return [];
  const t0 = ordered[0].t;
  const tEnd = Math.max(...ordered.map((c) => c.t + c.samples.length / sampleRate));
  const n = Math.max(1, Math.round((tEnd - t0) * sampleRate));
  const x = new Float32Array(n);
  for (const c of ordered) {
    const at = Math.round((c.t - t0) * sampleRate);
    if (at >= 0 && at < n) x.set(c.samples.subarray(0, Math.min(c.samples.length, n - at)), at);
  }

  // Prefix sum of squares → O(1) RMS for any window.
  const prefix = new Float64Array(n + 1);
  for (let i = 0; i < n; i++) prefix[i + 1] = prefix[i] + x[i] * x[i];

  const win = Math.max(1, Math.min(windowSamples, n));
  const hop = Math.max(1, hopSamples);
  const out: EnvelopeSample[] = [];
  for (let start = 0; start + win <= n; start += hop) {
    const rms = Math.sqrt((prefix[start + win] - prefix[start]) / win);
    out.push({ t: t0 + (start + win / 2) / sampleRate, rms });
  }
  return out;
}

export interface OnsetOptions {
  /** How far *before* the nominal onset to look (seconds). */
  earlyS?: number;
  /** How far *after* the nominal onset to look (seconds); covers real output latency. */
  lateS?: number;
  /** Envelope fraction of the burst peak that counts as audio (default 0.5). */
  thresholdFraction?: number;
  /** Quantile used for the noise floor when the quiet windows are too short (default 0.2). */
  noiseQuantile?: number;
}

export interface OnsetResult {
  /** One entry per expected burst: its onset (AudioContext s), or null if it wasn't heard. */
  onsets: Array<number | null>;
  noiseRms: number;
  peakRms: number;
  thresholdRms: number;
}

/** Percentile of a sorted numeric array (0..1). */
function percentile(sorted: readonly number[], q: number): number {
  if (!sorted.length) return 0;
  const i = Math.min(sorted.length - 1, Math.max(0, Math.floor(q * (sorted.length - 1))));
  return sorted[i];
}

/**
 * Find the acoustic onset of each expected burst in an RMS envelope.
 *
 * Onsets are searched per burst rather than by "first N peaks": a missed burst
 * stays null instead of shifting every later burst by one. The threshold is half
 * way between the measured noise floor and the measured burst peak, so a quiet
 * room and a loud room both work. The crossing is interpolated between envelope
 * samples for sub-window precision.
 */
export function detectOnsets(
  envelope: readonly EnvelopeSample[],
  expected: readonly number[],
  opts: OnsetOptions = {},
): OnsetResult {
  const { earlyS = 0.05, lateS = 0.5, thresholdFraction = 0.5, noiseQuantile = 0.2 } = opts;
  if (!envelope.length || !expected.length) {
    return { onsets: expected.map(() => null), noiseRms: 0, peakRms: 0, thresholdRms: 0 };
  }
  const sorted = envelope.slice().sort((a, b) => a.t - b.t);
  const windows = expected.map((e) => [e - earlyS, e + lateS] as const);
  const inWindow = (t: number) => windows.some(([a, b]) => t >= a && t <= b);

  // The gaps between search windows are true silence (the bursts are separated
  // by longer gaps), so they make a much better noise floor than the whole trace.
  const quiet = sorted.filter((s) => !inWindow(s.t)).map((s) => s.rms);
  const quietSorted = quiet.sort((a, b) => a - b);
  const noiseRms = quietSorted.length >= 10 ? percentile(quietSorted, 0.5) : percentile(sorted.map((s) => s.rms).sort((a, b) => a - b), noiseQuantile);

  let peakRms = 0;
  for (const s of sorted) if (inWindow(s.t) && s.rms > peakRms) peakRms = s.rms;
  // No signal worth measuring (muted output, wrong input, permission prompt unseen).
  if (peakRms < Math.max(noiseRms * 3, 0.002)) {
    return { onsets: expected.map(() => null), noiseRms, peakRms, thresholdRms: 0 };
  }
  const thresholdRms = noiseRms + thresholdFraction * (peakRms - noiseRms);

  const onsets = expected.map((e) => {
    const a = e - earlyS;
    const b = e + lateS;
    for (let i = 0; i < sorted.length; i++) {
      const s = sorted[i];
      if (s.t < a || s.t > b || s.rms < thresholdRms) continue;
      // Interpolate the crossing using the RMS slope; it is a better envelope
      // sample than the raw audio because it averages a whole waveform window.
      const prev = sorted[i - 1];
      if (prev && prev.t >= a && prev.rms < thresholdRms && s.rms > prev.rms) {
        const f = (thresholdRms - prev.rms) / (s.rms - prev.rms);
        return prev.t + Math.max(0, Math.min(1, f)) * (s.t - prev.t);
      }
      return s.t;
    }
    return null;
  });

  return { onsets, noiseRms, peakRms, thresholdRms };
}

export interface ClockPair {
  /** AudioContext time (seconds). */
  ctx: number;
  /** performance.now() at the same instant (ms). */
  perf: number;
}

export interface ClockFit {
  /** Map an AudioContext time (s) to performance.now() (ms). */
  toPerf(ctx: number): number;
  /** Number of usable pairs. */
  pairs: number;
  /** Median absolute deviation of the offset, ms (diagnostic). */
  spreadMs: number;
}

/**
 * Map the AudioContext clock onto `performance.now()`.
 *
 * Both clocks tick at the same rate for a probe-length recording, so a median
 * offset is more robust than a least-squares fit (which a single stalled frame
 * can bend). The spread is reported so a noisy mapping is visible in the JSON.
 */
export function fitCtxClock(pairs: readonly ClockPair[]): ClockFit {
  const offsets = pairs
    .filter((p) => Number.isFinite(p.ctx) && Number.isFinite(p.perf))
    .map((p) => p.perf - p.ctx * 1000)
    .sort((a, b) => a - b);
  if (!offsets.length) return { toPerf: () => NaN, pairs: 0, spreadMs: NaN };
  const mid = offsets.length >> 1;
  const offset = offsets.length % 2 ? offsets[mid] : (offsets[mid - 1] + offsets[mid]) / 2;
  const mad = offsets.reduce((sum, o) => sum + Math.abs(o - offset), 0) / offsets.length;
  return { toPerf: (ctx: number) => ctx * 1000 + offset, pairs: offsets.length, spreadMs: mad };
}
