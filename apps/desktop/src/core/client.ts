import { PROTOCOL_VERSION, isCompatible, msg, type AnyMessage, type MessageType, type PayloadMap } from "@hikari/protocol";

type Handler<T extends MessageType> = (payload: PayloadMap[T], env: Extract<AnyMessage, { type: T }>) => void;
type AnyHandler = (payload: never, env: never) => void;

/**
 * WebSocket client to the Python core (ws://127.0.0.1:<port>/ws).
 * Reconnects with backoff; performs the `hello` handshake and refuses a core
 * with an incompatible major protocol version.
 */
export class CoreClient {
  private ws?: WebSocket;
  private handlers = new Map<MessageType, Set<AnyHandler>>();
  private backoff = 250;
  private reconnectTimer?: ReturnType<typeof setTimeout>;
  private closed = false;
  private incompatible = false;
  connected = false;
  onStatus?: (connected: boolean, reason?: string) => void;

  constructor(private url: string) {}

  connect(): void {
    if (this.reconnectTimer !== undefined) {
      clearTimeout(this.reconnectTimer);
      this.reconnectTimer = undefined;
    }
    this.closed = false;
    this.incompatible = false;

    const ws = new WebSocket(this.url);
    this.ws = ws;
    ws.onopen = () => {
      if (this.ws !== ws || this.closed) return;
      this.backoff = 250;
      this.send("hello", { role: "ui", protocolVersion: PROTOCOL_VERSION, capabilities: ["tts.chunk.phonemes", "barge_in"] });
    };
    ws.onmessage = (ev) => {
      let m: AnyMessage;
      try {
        m = JSON.parse(ev.data as string) as AnyMessage;
      } catch {
        return;
      }
      if (m.type === "hello") {
        if (!isCompatible(m.payload.protocolVersion)) {
          this.incompatible = true;
          this.connected = false;
          this.onStatus?.(false, `core speaks protocol ${m.payload.protocolVersion}`);
          ws.close();
          return;
        }
        this.connected = true;
        this.onStatus?.(true);
      }
      this.handlers.get(m.type)?.forEach((h) => h(m.payload as never, m as never));
    };
    ws.onclose = () => {
      if (this.ws !== ws) return;
      this.connected = false;
      // The incompatibility reason was already reported with the hello frame.
      // Keep it intact and wait for an explicit connect() after the core is fixed.
      if (this.incompatible) return;
      this.onStatus?.(false);
      if (!this.closed) {
        const delay = this.backoff;
        this.backoff = Math.min(this.backoff * 2, 5000);
        this.reconnectTimer = setTimeout(() => {
          this.reconnectTimer = undefined;
          if (!this.closed && !this.incompatible) this.connect();
        }, delay);
      }
    };
  }

  on<T extends MessageType>(type: T, h: Handler<T>): () => void {
    let set = this.handlers.get(type);
    if (!set) this.handlers.set(type, (set = new Set()));
    // Stored type-erased; dispatch is keyed by `type`, so payloads always match.
    const erased = h as unknown as AnyHandler;
    set.add(erased);
    return () => set!.delete(erased);
  }

  /** Dispatch a message locally as if it came from core (used by the dev mock). */
  inject(m: AnyMessage): void {
    this.handlers.get(m.type)?.forEach((h) => h(m.payload as never, m as never));
  }

  send<T extends MessageType>(type: T, payload: PayloadMap[T], extra?: { id?: string; replyTo?: string; turnId?: string }): void {
    if (this.ws?.readyState === WebSocket.OPEN) this.ws.send(JSON.stringify(msg(type, payload, extra)));
  }

  close(): void {
    this.closed = true;
    if (this.reconnectTimer !== undefined) {
      clearTimeout(this.reconnectTimer);
      this.reconnectTimer = undefined;
    }
    this.ws?.close();
  }
}
