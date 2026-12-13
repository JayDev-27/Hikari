// AudioWorklet (dev only): raw mic → 512-sample chunks stamped with the
// AudioContext time of their first sample. A/V sync's acoustic mode uses this
// instead of the 16 kHz STT capture so onsets keep sample-level timing and the
// context clock (not just frame arrival) is available. See avSyncMic.ts.
declare const currentTime: number;
declare const sampleRate: number;
declare function registerProcessor(name: string, ctor: unknown): void;
declare class AudioWorkletProcessor {
  readonly port: MessagePort;
}

const CHUNK = 512;

class AvSyncMicProcessor extends AudioWorkletProcessor {
  private buf = new Float32Array(CHUNK);
  private n = 0;
  private start = 0;

  process(inputs: Float32Array[][]): boolean {
    const ch = inputs[0]?.[0];
    if (!ch || !ch.length) return true;
    let i = 0;
    while (i < ch.length) {
      if (this.n === 0) this.start = currentTime + i / sampleRate;
      const take = Math.min(ch.length - i, CHUNK - this.n);
      this.buf.set(ch.subarray(i, i + take), this.n);
      this.n += take;
      i += take;
      if (this.n === CHUNK) {
        const out = this.buf;
        this.port.postMessage({ t: this.start, samples: out }, [out.buffer]);
        this.buf = new Float32Array(CHUNK);
        this.n = 0;
      }
    }
    return true; // keep the node alive for the whole probe
  }
}

registerProcessor("hikari-avsync-mic", AvSyncMicProcessor);
