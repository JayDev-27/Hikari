import { msg, type Phoneme } from "@hikari/protocol";
import { encodePcm16 } from "../audio/playback";
import { analyzeSync, ctxToPerfMs, type FrameSample, type SyncReport } from "../lipsync/avsync";
import { detectOnsets, fitCtxClock, type ClockPair } from "../lipsync/acoustic";
import { AcousticCapture } from "./avSyncMic";
import type { StageRuntime } from "../stage/runtime";

/**
 * In-app A/V sync probe (dev: VITE_AVSYNC=1). Plays a calibrated turn — sharp
 * "a" bursts separated by silence — through the real path (protocol → playback
 * queue → lip sync → renderer), records the mouth opening on every rendered
 * frame, and compares each burst's *heard* onset with the first displayed frame
 * where the mouth is half open. Logs one `AVSYNC {json}` line.
 *
 * Two sources of "heard":
 *  - reported (default): AudioContext output timestamp, i.e. WebAudio's own
 *    output-latency estimate. This validates scheduling/compensation, but it can
 *    be wrong for Bluetooth.
 *  - acoustic (`--mic` / VITE_AVSYNC_MIC=1): the microphone hears the bursts.
 *    Onsets come from the capture envelope, on the AudioContext processing
 *    clock, and are mapped to performance.now() (the frame clock) by sampling
 *    both clocks. The result is reported next to the reported-latency number,
 *    plus how much later the mic heard each burst than WebAudio claimed.
 *
 * Frame time stays honest: a frame's mouth value is sampled for its *displayed*
 * time (`audibleTime() + frameInterval`), and the analysis adds one measured
 * frame interval to the rAF timestamp (the next vsync). The mic measurement does
 * not use `audibleTime()` at all.
 */
const SR = 24000;
const BURSTS = 10;
const GAP_MS = 450;
const VOWEL_MS = 150;

interface Sample extends FrameSample {
  ctx: number;
  perf: number;
}

const round = (x: number) => Math.round(x * 10) / 10;

function median(xs: readonly number[]): number {
  if (!xs.length) return NaN;
  const s = xs.slice().sort((a, b) => a - b);
  const mid = s.length >> 1;
  return s.length % 2 ? s[mid] : (s[mid - 1] + s[mid]) / 2;
}

/** The compact per-run numbers shared by both measurement modes. */
function summary(r: SyncReport) {
  return {
    toleranceMs: r.toleranceMs,
    offsetsMs: r.offsets.map(round),
    meanMs: round(r.meanMs),
    minMs: round(r.minMs),
    maxMs: round(r.maxMs),
    jitterMs: round(r.jitterMs),
    missed: r.missed,
  };
}

function buildTurn(): { pcm: Float32Array; phonemes: Phoneme[]; onsetsMs: number[] } {
  const phonemes: Phoneme[] = [];
  const onsetsMs: number[] = [];
  let t = 0;
  for (let i = 0; i < BURSTS; i++) {
    phonemes.push({ p: "sil", start: t, end: t + GAP_MS });
    t += GAP_MS;
    onsetsMs.push(t);
    phonemes.push({ p: "a", start: t, end: t + VOWEL_MS });
    t += VOWEL_MS;
  }
  phonemes.push({ p: "sil", start: t, end: t + GAP_MS });
  t += GAP_MS;
  const pcm = new Float32Array(Math.ceil((t / 1000) * SR));
  for (const on of onsetsMs) {
    const s0 = Math.round((on / 1000) * SR);
    const n = Math.round((VOWEL_MS / 1000) * SR);
    for (let i = 0; i < n; i++) {
      // Sharp onset (1 ms ramp): a buzz with energy around the /a/ formants.
      const env = Math.min(1, i / 24, (n - i) / 240);
      let v = 0;
      for (let h = 1; h <= 12; h++) v += Math.sin((2 * Math.PI * 200 * h * i) / SR) * Math.exp(-(((200 * h - 800) / 500) ** 2));
      pcm[s0 + i] = 0.25 * env * v;
    }
  }
  return { pcm, phonemes, onsetsMs };
}

function savedMicDevice(): string | undefined {
  try {
    return localStorage.getItem("hikari.micDevice") || undefined;
  } catch {
    return undefined;
  }
}

/**
 * Accept either a saved device id or a label substring, so a loopback device
 * (BlackHole, Loopback — they appear as audio inputs) can be picked by name:
 * `--mic-device=BlackHole`. Labels are empty until microphone permission is
 * granted, so on a first run we open the default mic once (which asks), then
 * enumerate again. An unknown spec falls through to getUserMedia's error.
 */
async function resolveMic(spec?: string): Promise<string | undefined> {
  if (!spec) return undefined;
  const list = () => navigator.mediaDevices.enumerateDevices().catch(() => [] as MediaDeviceInfo[]);
  let devices = await list();
  if (!devices.some((d) => d.kind === "audioinput" && d.label)) {
    const probe = await navigator.mediaDevices.getUserMedia({ audio: true }).catch(() => undefined);
    probe?.getTracks().forEach((t) => t.stop());
    devices = await list();
  }
  const match =
    devices.find((d) => d.kind === "audioinput" && d.deviceId === spec) ??
    devices.find((d) => d.kind === "audioinput" && d.label.toLowerCase().includes(spec.toLowerCase()));
  return match?.deviceId ?? spec;
}

export async function runAvSyncProbe(rt: StageRuntime): Promise<void> {
  const wantMic = import.meta.env.VITE_AVSYNC_MIC === "1";
  const { pcm, phonemes, onsetsMs } = buildTurn();
  const samples: Sample[] = [];
  const clock: ClockPair[] = [];
  const ctx = rt.playback.ctx;
  rt.onFrame = (t, open) => {
    const ts = ctx.getOutputTimestamp();
    samples.push({ t, open, ctx: ts.contextTime ?? 0, perf: ts.performanceTime ?? 0 });
    // Same instant on both clocks: maps the worklet's capture timestamps to the
    // rAF/performance clock the rendered frames are stamped with. Skip a
    // suspended context: its currentTime is frozen and would poison the median.
    if (ctx.state === "running" && ctx.currentTime > 0) clock.push({ ctx: ctx.currentTime, perf: performance.now() });
  };

  let mic: AcousticCapture | undefined;
  if (wantMic) {
    console.warn("AVSYNC opening microphone (grant permission if macOS asks)…");
    mic = new AcousticCapture(ctx);
    try {
      await mic.open(await resolveMic(import.meta.env.VITE_AVSYNC_MIC_DEVICE || savedMicDevice()));
      // Samples flow only after the worklet is connected; wait for one, then let
      // the device settle before the first burst (some inputs ramp their gain).
      const warmAt = performance.now();
      while (mic.chunkCount === 0 && performance.now() - warmAt < 2500) {
        await new Promise((r) => setTimeout(r, 50));
      }
      if (mic.chunkCount === 0) throw new Error("microphone opened but produced no samples");
      await new Promise((r) => setTimeout(r, 400));
    } catch (e) {
      rt.onFrame = undefined;
      mic.close();
      const message = e instanceof Error ? e.message : String(e);
      console.warn(`AVSYNC ${JSON.stringify({ pass: false, mode: "mic", error: `microphone unavailable: ${message}` })}`);
      return;
    }
  }
  const micDevice = mic?.activeLabel ?? "";
  const reportedLatency = (mic?.settings as { latency?: number } | undefined)?.latency;

  const turnId = "avsync";
  // Frame pacing is measured only from here: frames drawn while the permission
  // prompt or device setup was pending are idle-tier (~30 fps) and would skew it.
  const burstFrom = samples.length;
  rt.core.inject(msg("turn.start", { reason: "text" }, { turnId }));
  rt.core.inject(
    msg("tts.chunk", { seq: 0, sampleRate: SR, encoding: "pcm_s16le", pcm: encodePcm16(pcm), text: "A/V sync probe", phonemes, phonemeSource: "tts" }, { turnId }),
  );
  const chunk = rt.playback.scheduled.find((c) => c.seq === 0);
  if (!chunk) throw new Error("probe chunk was not scheduled");
  const totalMs = (pcm.length / SR) * 1000;
  // Extra tail for acoustic mode: real device latency can exceed the reported
  // one by a few hundred ms, and the last burst must still reach the mic.
  await new Promise((r) => setTimeout(r, totalMs + (wantMic ? 1200 : 800)));
  rt.onFrame = undefined;

  const envelope = mic?.envelope() ?? [];
  mic?.close();

  const base = {
    frameMs: 0,
    frames: samples.length,
    outputLatencyMs: round((ctx.outputLatency || 0) * 1000),
    baseLatencyMs: round((ctx.baseLatency || 0) * 1000),
    sampleRate: ctx.sampleRate,
  };

  // Heard onset of each burst on the performance clock, using the output
  // timestamp captured at the frame nearest that moment (clock drift-safe).
  const valid = samples.filter((s) => s.perf > 0);
  if (!valid.length) {
    console.warn(`AVSYNC ${JSON.stringify({ pass: false, mode: wantMic ? "mic" : "reported", error: "no output timestamps (AudioContext not running?)", frames: samples.length, ctxState: ctx.state })}`);
    return;
  }
  const audioOnsets = onsetsMs.map((ms) => {
    const ctxOnset = chunk.ctxStart + ms / 1000;
    const near = valid.reduce((best, s) => (Math.abs(s.ctx - ctxOnset) < Math.abs(best.ctx - ctxOnset) ? s : best), valid[0]);
    return ctxToPerfMs(ctxOnset, { contextTime: near.ctx, performanceTime: near.perf });
  });
  const paced = samples.slice(burstFrom);
  const dts = paced.slice(1).map((s, i) => s.t - paced[i].t).sort((a, b) => a - b);
  const frameMs = dts[Math.floor(dts.length / 2)] ?? 16.7;
  base.frameMs = round(frameMs);
  const raw = analyzeSync(audioOnsets, samples);
  const reported = analyzeSync(audioOnsets, samples, { displayLatencyMs: frameMs });

  if (!wantMic) {
    console.warn(
      `AVSYNC ${JSON.stringify({
        pass: reported.pass,
        mode: "reported",
        ...summary(reported),
        rawMeanMs: round(raw.meanMs),
        ...base,
      })}`,
    );
    return;
  }

  const expectedCtx = onsetsMs.map((ms) => chunk.ctxStart + ms / 1000);
  const detected = detectOnsets(envelope, expectedCtx);
  const acousticCtx = detected.onsets.filter((t): t is number => t !== null);
  const micMissed = expectedCtx.length - acousticCtx.length;
  if (!acousticCtx.length) {
    console.warn(
      `AVSYNC ${JSON.stringify({
        pass: false,
        mode: "mic",
        error: "microphone heard no bursts (check input device, permission and output volume)",
        noiseRms: round(detected.noiseRms * 1e4) / 1e4,
        peakRms: round(detected.peakRms * 1e4) / 1e4,
        reported: { pass: reported.pass, ...summary(reported), rawMeanMs: round(raw.meanMs) },
        ...base,
      })}`,
    );
    return;
  }

  const clockFit = fitCtxClock(clock);
  if (!clockFit.pairs) {
    console.warn(
      `AVSYNC ${JSON.stringify({
        pass: false,
        mode: "mic",
        error: "no AudioContext/performance clock samples (was the audio context running?)",
        reported: { pass: reported.pass, ...summary(reported), rawMeanMs: round(raw.meanMs) },
        ...base,
      })}`,
    );
    return;
  }
  const acousticOnsets = acousticCtx.map((t) => clockFit.toPerf(t));
  // Wider search than the reported mode: a Bluetooth misreport can push lips a
  // few hundred ms away, but the 600 ms burst period keeps the window safe.
  const acoustic = analyzeSync(acousticOnsets, samples, { displayLatencyMs: frameMs, searchBeforeMs: 300, windowMs: 300 });
  // How much later did the mic hear each burst than WebAudio said it would?
  const delays = detected.onsets.flatMap((t, i) => (t === null ? [] : [clockFit.toPerf(t) - audioOnsets[i]]));
  const inputLatencyMs = typeof reportedLatency === "number" && Number.isFinite(reportedLatency) && reportedLatency > 0
    ? (reportedLatency < 1 ? reportedLatency * 1000 : reportedLatency) // spec says seconds
    : null;

  const micPass = acoustic.pass && micMissed === 0;
  console.warn(
    `AVSYNC ${JSON.stringify({
      pass: micPass,
      mode: "mic",
      ...summary(acoustic),
      missed: acoustic.missed + micMissed,
      rawMeanMs: round(raw.meanMs),
      reported: { pass: reported.pass, ...summary(reported), rawMeanMs: round(raw.meanMs) },
      acoustic: {
        delayVsReportedMs: round(median(delays)),
        detected: acousticCtx.length,
        expected: expectedCtx.length,
        noiseRms: round(detected.noiseRms * 1e4) / 1e4,
        peakRms: round(detected.peakRms * 1e4) / 1e4,
        thresholdRms: round(detected.thresholdRms * 1e4) / 1e4,
        clockSpreadMs: round(clockFit.spreadMs),
        clockPairs: clockFit.pairs,
        inputLatencyMs: inputLatencyMs === null ? null : round(inputLatencyMs),
        device: micDevice,
        note: "Mic capture is stamped at processing time; input-path latency is not exposed by WebAudio, so the true offset is slightly more positive.",
      },
      ...base,
    })}`,
  );
}
