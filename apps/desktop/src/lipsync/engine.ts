import type { Phoneme } from "@hikari/protocol";
import { ZERO_VISEMES, type Visemes } from "../avatar/types";
import { markLanguages, resolvePhoneme, splitDiphthong, type PhonemeLanguage, type VisemeTarget } from "./phonemeMap";

const KEYS = ["aa", "ih", "ou", "ee", "oh"] as const;

interface Segment {
  /** Absolute AudioContext time (s). */
  start: number;
  end: number;
  target: VisemeTarget;
  stress: number;
}

/**
 * Phoneme-driven lip sync.
 *
 * - Segments are stored on the **AudioContext clock** (chunk start + phoneme ms),
 *   so visuals are locked to the audio scheduler, not to message arrival.
 * - Coarticulation: Cohen–Massaro dominance blending — each segment's influence
 *   decays exponentially outside its span; bilabials dominate so lips close fully.
 * - Attack/release envelope smooths frame to frame (fast open, slower close).
 * - Jaw follows audio energy (if an analyser RMS is provided) on top of the shape.
 * - Fallback with no phonemes: energy + spectral band → a/i/u/e/o heuristic.
 * - Hindi/Hinglish: per-phoneme language (phonemeMap.markLanguages) picks the open Hindi schwa or the reduced
 *   English one; aspirated stops release with a puff, breathy-voiced (ʱ) ones with a longer, more open murmur.
 */
export class LipSyncEngine {
  private segs: Segment[] = [];
  // These buffers are mutated in place by sample(); the returned visemes are a live view,
  // not a snapshot. AvatarController.setVisemes keeps this reference between frames.
  private readonly cur: Visemes = { ...ZERO_VISEMES };
  private readonly target: Visemes = { ...ZERO_VISEMES };
  attack = 0.035; // s, time constant for opening
  release = 0.07; // s, time constant for closing

  /**
   * Register phonemes for a chunk that starts playing at `ctxStart` (AudioContext seconds). `language` is the
   * chunk's (TtsChunk.language): Hindi, English or Hinglish, refined per phoneme.
   */
  addChunk(ctxStart: number, phonemes: Phoneme[], language?: string): void {
    const langs = markLanguages(phonemes.map((ph) => ph.p), language);
    phonemes.forEach((ph, i) => {
      const start = ctxStart + ph.start / 1000;
      const end = ctxStart + ph.end / 1000;
      const parts = splitDiphthong(ph.p);
      if (parts) {
        const mid = (start + end) / 2;
        this.push(parts[0], start, mid, ph.stress, langs[i]);
        this.push(parts[1], mid, end, ph.stress, langs[i]);
      } else {
        this.push(ph.p, start, end, ph.stress, langs[i]);
      }
    });
    this.segs.sort((a, b) => a.start - b.start);
  }

  private push(p: string, start: number, end: number, stress?: number, lang?: PhonemeLanguage) {
    const r = resolvePhoneme(p, lang);
    const s = stress ?? (r.stressed ? 0.8 : 0.5);
    // Release after an aspirated stop: a short open puff (ʰ), or a longer, more open murmur (ʱ, breathy voice).
    const puff: VisemeTarget = r.breathy ? { v: { aa: 0.38 }, dominance: 0.65, spread: 0.04 } : { v: { aa: 0.24, ih: 0.05 }, dominance: 0.5, spread: 0.03 };
    if (r.aspirated && r.target.closed) {
      // Lips seal for most of the stop (never less than 60 %), then open with the release.
      const split = start + (end - start) * (r.breathy ? 0.6 : 0.7);
      this.segs.push({ start, end: split, target: r.target, stress: s });
      this.segs.push({ start: split, end, target: puff, stress: s });
    } else if (r.aspirated && end - start > 0.04) {
      const split = start + (end - start) * (r.breathy ? 0.55 : 0.65);
      this.segs.push({ start, end: split, target: r.target, stress: s });
      this.segs.push({ start: split, end, target: puff, stress: s });
    } else {
      this.segs.push({ start, end, target: r.target, stress: s });
    }
  }

  /** Drop everything (barge-in). */
  clear(): void {
    this.segs = [];
  }

  get hasPending(): boolean {
    return this.segs.length > 0;
  }

  /**
   * Visemes at audible time `t` (AudioContext seconds, already latency-compensated).
   * `energy` 0..1 normalised RMS of what is playing now; `dt` frame delta.
   *
   * The returned engine-owned object is reused and mutated by the next call.
   * Copy it only when a caller needs to retain a stable snapshot.
   */
  sample(t: number, dt: number, energy?: number, fallback?: Visemes): Visemes {
    // Forget segments well in the past.
    while (this.segs.length && this.segs[0].end < t - 0.5) this.segs.shift();

    const target = this.target;
    if (this.segs.length) {
      this.blend(t);
    } else {
      const source = fallback ?? ZERO_VISEMES;
      target.aa = source.aa;
      target.ih = source.ih;
      target.ou = source.ou;
      target.ee = source.ee;
      target.oh = source.oh;
    }

    if (energy !== undefined && this.segs.length) {
      // Jaw follows energy: scale openness 0.55..1.15 with loudness.
      const k = 0.55 + 0.6 * Math.min(1, energy);
      target.aa *= k;
      target.ih *= k;
      target.ou *= k;
      target.ee *= k;
      target.oh *= k;
    }

    // Attack/release envelopes per channel, updating the same object each frame.
    for (const key of KEYS) {
      const current = this.cur[key];
      const tau = target[key] > current ? this.attack : this.release;
      const a = 1 - Math.exp(-dt / tau);
      this.cur[key] = current + (target[key] - current) * a;
    }
    return this.cur;
  }

  private blend(t: number): void {
    // Reuse the target buffer instead of allocating an accumulator every frame.
    const acc = this.target;
    acc.aa = 0;
    acc.ih = 0;
    acc.ou = 0;
    acc.ee = 0;
    acc.oh = 0;
    let wsum = 0;
    // Bilabial closure gate: dominance blending alone lets neighbouring vowels
    // leak through, but lips must seal on m/b/p. Ramp in/out over ~20 ms.
    let closure = 0;
    // Only segments within a small window matter.
    for (const s of this.segs) {
      if (s.start > t + 0.25) break;
      if (s.end < t - 0.25) continue;
      if (s.target.closed && t >= s.start && t <= s.end) {
        // Ramp over 20 ms, or a third of a short stop (fast Hindi speech has 30–40 ms bilabials), so even a short
        // m/b/p reaches a full seal in its middle.
        const edge = Math.min(t - s.start, s.end - t);
        closure = Math.max(closure, Math.min(1, edge / Math.min(0.02, (s.end - s.start) / 3)));
      }
      const d = t < s.start ? s.start - t : t > s.end ? t - s.end : 0;
      const w = s.target.dominance * (0.75 + 0.5 * s.stress) * Math.exp(-d / s.target.spread);
      if (w < 1e-3) continue;
      wsum += w;
      for (const key of KEYS) acc[key] += w * (s.target.v[key] ?? 0);
    }
    if (wsum < 1e-3) {
      // Do not leak the tiny partial sums into the reused target buffer.
      // The previous implementation returned a fresh all-zero object here.
      acc.aa = 0;
      acc.ih = 0;
      acc.ou = 0;
      acc.ee = 0;
      acc.oh = 0;
      return;
    }
    // Add a "rest" pseudo-segment so isolated short phonemes don't snap fully open.
    const rest = 0.15;
    const norm = (wsum + rest) / (1 - closure);
    for (const key of KEYS) acc[key] /= norm;
  }
}

/**
 * Energy/formant fallback when no phoneme timings exist: uses band energies of
 * an AnalyserNode spectrum. Rough but better than plain mouth-flapping.
 *  low band (F1 ~ 300–900 Hz) ↔ jaw opening;  high/low ratio (F2 region) ↔ i/e vs o/u.
 */
export function visemesFromSpectrum(freq: Float32Array, sampleRate: number, rms: number): Visemes {
  if (rms < 0.01) return { ...ZERO_VISEMES };
  const bin = sampleRate / 2 / freq.length;
  const band = (lo: number, hi: number) => {
    let s = 0;
    let n = 0;
    for (let i = Math.floor(lo / bin); i < Math.min(freq.length, Math.ceil(hi / bin)); i++) {
      s += Math.pow(10, freq[i] / 20);
      n++;
    }
    return n ? s / n : 0;
  };
  const f1 = band(300, 900);
  const f2lo = band(700, 1300);
  const f2hi = band(1700, 2800);
  const open = Math.min(1, rms * 6);
  const front = f2hi / (f2lo + 1e-6); // high → i/e, low → o/u
  const jaw = f1 / (f1 + f2hi + 1e-6);
  const v: Visemes = { ...ZERO_VISEMES };
  if (front > 0.9) {
    v.ih = open * (1 - jaw);
    v.ee = open * jaw;
  } else if (front < 0.35) {
    v.ou = open * (1 - jaw);
    v.oh = open * jaw;
  } else {
    v.aa = open;
  }
  return v;
}

/** Live2D standard params from visemes. form: -1 (pucker/frown) .. 1 (wide/smile). */
export function visemesToLive2D(v: Visemes): { open: number; form: number } {
  const open = Math.min(1, v.aa * 1.0 + v.oh * 0.85 + v.ee * 0.6 + v.ou * 0.45 + v.ih * 0.35);
  const total = v.aa + v.ih + v.ou + v.ee + v.oh + 1e-6;
  const form = (v.ih * 0.9 + v.ee * 0.6 - v.ou * 0.9 - v.oh * 0.5) / Math.max(0.22, total);
  return { open, form: Math.max(-1, Math.min(1, form)) };
}
