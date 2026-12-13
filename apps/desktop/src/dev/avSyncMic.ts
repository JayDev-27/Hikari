import workletUrl from "./avSyncMicWorklet.ts?worker&url";
import { envelopeFromChunks, type AudioChunk, type EnvelopeSample } from "../lipsync/acoustic";

/**
 * Raw microphone capture for the acoustic A/V sync probe (issue #28).
 *
 * Mirrors `audio/capture.ts` (same AudioContext as playback, so the permission
 * and clock domains match) but deliberately differs in three ways:
 *  - echo cancellation / noise suppression / AGC are OFF: WebKit's canceller
 *    removes audio this WebView plays, which would erase the very bursts we are
 *    measuring;
 *  - chunks are raw at the context rate, stamped with the worklet's
 *    `currentTime`, instead of 20 ms 16 kHz STT frames;
 *  - only the probe owns the node, so it is created and closed per run.
 */
export class AcousticCapture {
  private stream?: MediaStream;
  private source?: MediaStreamAudioSourceNode;
  private node?: AudioWorkletNode;
  private sink?: GainNode;
  private moduleLoaded = false;
  private chunks: AudioChunk[] = [];
  activeLabel = "";
  settings: MediaTrackSettings = {};

  constructor(private readonly ctx: AudioContext) {}

  get isOpen(): boolean {
    return !!this.stream;
  }

  get chunkCount(): number {
    return this.chunks.length;
  }

  async open(deviceId?: string): Promise<void> {
    if (this.stream) return;
    if (!this.moduleLoaded) {
      await this.ctx.audioWorklet.addModule(workletUrl);
      this.moduleLoaded = true;
    }
    const stream = await navigator.mediaDevices.getUserMedia({
      audio: {
        deviceId: deviceId ? { exact: deviceId } : undefined,
        channelCount: 1,
        echoCancellation: false,
        noiseSuppression: false,
        autoGainControl: false,
      },
    });
    if (this.ctx.state === "suspended") await this.ctx.resume();
    this.stream = stream;
    const track = stream.getAudioTracks()[0];
    this.activeLabel = track?.label ?? "";
    this.settings = track?.getSettings?.() ?? {};
    this.source = this.ctx.createMediaStreamSource(stream);
    this.node = new AudioWorkletNode(this.ctx, "hikari-avsync-mic", {
      numberOfInputs: 1,
      numberOfOutputs: 1,
      channelCount: 1,
    });
    this.node.port.onmessage = (e: MessageEvent<AudioChunk>) => {
      if (e.data?.samples?.length) this.chunks.push(e.data);
    };
    // Pull the worklet through the graph without making any sound.
    this.sink = this.ctx.createGain();
    this.sink.gain.value = 0;
    this.source.connect(this.node).connect(this.sink).connect(this.ctx.destination);
  }

  /** Mono RMS envelope of everything captured so far (empty if still warming up). */
  envelope(windowSamples = 256, hopSamples = 64): EnvelopeSample[] {
    return envelopeFromChunks(this.chunks, this.ctx.sampleRate, windowSamples, hopSamples);
  }

  close(): void {
    this.node?.port.close();
    this.source?.disconnect();
    this.node?.disconnect();
    this.sink?.disconnect();
    this.stream?.getTracks().forEach((t) => t.stop());
    this.stream = this.source = this.node = this.sink = undefined;
    this.chunks = [];
    this.activeLabel = "";
    this.settings = {};
  }
}
