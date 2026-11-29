import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { PROTOCOL_VERSION, msg } from "@hikari/protocol";
import { CoreClient } from "./client";

class FakeWebSocket {
  static readonly CONNECTING = 0;
  static readonly OPEN = 1;
  static readonly CLOSING = 2;
  static readonly CLOSED = 3;

  static instances: FakeWebSocket[] = [];
  readyState = FakeWebSocket.CONNECTING;
  onopen: ((event: Event) => void) | null = null;
  onmessage: ((event: MessageEvent) => void) | null = null;
  onclose: ((event: CloseEvent) => void) | null = null;
  sent: string[] = [];

  constructor(readonly url: string) {
    FakeWebSocket.instances.push(this);
  }

  open(): void {
    this.readyState = FakeWebSocket.OPEN;
    this.onopen?.({} as Event);
  }

  receive(message: unknown): void {
    this.onmessage?.({ data: JSON.stringify(message) } as MessageEvent);
  }

  send(data: string): void {
    this.sent.push(data);
  }

  close(): void {
    this.readyState = FakeWebSocket.CLOSED;
    this.onclose?.({} as CloseEvent);
  }
}

const OriginalWebSocket = globalThis.WebSocket;

beforeEach(() => {
  FakeWebSocket.instances = [];
  vi.useFakeTimers();
  globalThis.WebSocket = FakeWebSocket as unknown as typeof WebSocket;
});

afterEach(() => {
  globalThis.WebSocket = OriginalWebSocket;
  vi.useRealTimers();
});

const latestSocket = () => FakeWebSocket.instances.at(-1)!;

describe("CoreClient", () => {
  it("sends the hello handshake when the socket opens and accepts a compatible core", () => {
    const client = new CoreClient("ws://core.test/ws");
    const status = vi.fn();
    client.onStatus = status;

    client.connect();
    const ws = latestSocket();
    expect(ws.url).toBe("ws://core.test/ws");
    expect(ws.sent).toEqual([]);

    ws.open();
    const hello = JSON.parse(ws.sent[0]);
    expect(hello).toMatchObject({
      type: "hello",
      payload: { role: "ui", protocolVersion: PROTOCOL_VERSION, capabilities: ["tts.chunk.phonemes", "barge_in"] },
    });

    ws.receive(msg("hello", { role: "core", protocolVersion: PROTOCOL_VERSION }));
    expect(client.connected).toBe(true);
    expect(status).toHaveBeenCalledWith(true);
  });

  it("preserves the incompatible protocol reason and does not retry until connect is called again", () => {
    const client = new CoreClient("ws://core.test/ws");
    const status = vi.fn();
    client.onStatus = status;

    client.connect();
    const ws = latestSocket();
    ws.open();
    ws.receive(msg("hello", { role: "core", protocolVersion: "99.0.0" }));

    expect(client.connected).toBe(false);
    expect(status).toHaveBeenCalledTimes(1);
    expect(status).toHaveBeenCalledWith(false, "core speaks protocol 99.0.0");

    vi.advanceTimersByTime(30_000);
    expect(FakeWebSocket.instances).toHaveLength(1);
    expect(status).toHaveBeenCalledTimes(1);

    client.connect();
    expect(FakeWebSocket.instances).toHaveLength(2);
  });

  it("reconnects with 250 ms doubling backoff, caps at 5 seconds, and resets after open", () => {
    const client = new CoreClient("ws://core.test/ws");
    client.connect();
    latestSocket().open();

    const delays = [250, 500, 1000, 2000, 4000, 5000, 5000];
    for (const delay of delays) {
      latestSocket().close();
      const count = FakeWebSocket.instances.length;
      vi.advanceTimersByTime(delay - 1);
      expect(FakeWebSocket.instances).toHaveLength(count);
      vi.advanceTimersByTime(1);
      expect(FakeWebSocket.instances).toHaveLength(count + 1);
    }

    // A successful open resets the next retry to 250 ms.
    latestSocket().open();
    latestSocket().close();
    const count = FakeWebSocket.instances.length;
    vi.advanceTimersByTime(249);
    expect(FakeWebSocket.instances).toHaveLength(count);
    vi.advanceTimersByTime(1);
    expect(FakeWebSocket.instances).toHaveLength(count + 1);
  });

  it("stops a pending reconnect when close() is called", () => {
    const client = new CoreClient("ws://core.test/ws");
    client.connect();
    latestSocket().close();

    client.close();
    vi.advanceTimersByTime(10_000);

    expect(FakeWebSocket.instances).toHaveLength(1);
  });

  it("returns an unsubscribe function that removes the registered handler", () => {
    const client = new CoreClient("ws://core.test/ws");
    const handler = vi.fn();
    const unsubscribe = client.on("state", handler);

    client.inject(msg("state", { state: "idle" }));
    expect(handler).toHaveBeenCalledTimes(1);
    expect(handler).toHaveBeenCalledWith({ state: "idle" }, expect.objectContaining({ type: "state" }));

    unsubscribe();
    client.inject(msg("state", { state: "thinking" }));
    expect(handler).toHaveBeenCalledTimes(1);
  });

  it("does not send messages while the socket is not open", () => {
    const client = new CoreClient("ws://core.test/ws");
    client.connect();

    client.send("text.in", { text: "hello" });
    expect(latestSocket().sent).toEqual([]);

    latestSocket().open();
    const sentBefore = latestSocket().sent.length;
    client.send("text.in", { text: "hello" });
    expect(latestSocket().sent).toHaveLength(sentBefore + 1);
  });
});
