import { describe, expect, it, vi, beforeEach, afterEach } from "vitest";
import type { Mock } from "vitest";

vi.hoisted(() => {
  const w = globalThis as unknown as Record<string, unknown>;
  w.screen = { width: 1600, height: 1000 };
  w.window = {
    __TAURI_INTERNALS__: {},
    innerWidth: 400,
    innerHeight: 300,
    addEventListener: vi.fn(),
    removeEventListener: vi.fn(),
    setInterval: globalThis.setInterval.bind(globalThis),
    clearInterval: globalThis.clearInterval.bind(globalThis),
  };
  w.requestAnimationFrame = () => 0;
  w.cancelAnimationFrame = () => {};
  w.AudioContext = class {
    createGain() {
      const gain = { value: 1 };
      return { connect: (target: unknown) => target, gain };
    }
    createAnalyser() {
      return { fftSize: 0, smoothingTimeConstant: 0, connect: () => {} };
    }
  };
});

import { StageRuntime } from "./runtime";
import type { CoreClient } from "../core/client";
import type { VoiceInput } from "../audio/voiceInput";
import type { AvatarController } from "../avatar/types";
import { useStage } from "../state/stage";

type StageStore = ReturnType<typeof useStage.getState>;

const mockListen = vi.fn();
const mockInvoke = vi.fn();
const mockStartDragging = vi.fn(() => Promise.resolve());

vi.mock("@tauri-apps/api/core", () => ({
  invoke: (...args: unknown[]) => mockInvoke(...args),
}));
vi.mock("@tauri-apps/api/window", () => ({
  getCurrentWindow: () => ({ startDragging: mockStartDragging }),
}));

vi.mock("@tauri-apps/api/event", () => ({
  listen: (...args: unknown[]) => {
    mockListen(...args);
    return Promise.resolve(vi.fn());
  },
  emit: vi.fn(),
  emitTo: vi.fn(),
}));

vi.mock("../state/stage", () => ({
  useStage: {
    getState: vi.fn(),
    setState: vi.fn(),
  },
}));

const mockSend = vi.fn();
const mockCore = {
  send: mockSend,
  connected: true,
  inject: vi.fn(),
  connect: vi.fn(),
  close: vi.fn(),
} as unknown as CoreClient;

const mockVoice = {
  pttDown: vi.fn(() => Promise.resolve()),
  pttUp: vi.fn(() => true),
  mic: { isOpen: false, close: vi.fn() },
  state: { mode: "ptt", muted: false, open: false, streaming: false, label: "" },
  destroy: vi.fn(),
} as unknown as VoiceInput & {
  pttDown: Mock;
  pttUp: Mock;
};

const mockAvatar = {
  setState: vi.fn(),
  setVisemes: vi.fn(),
  setExpression: vi.fn(),
  lookAt: vi.fn(),
  playMotion: vi.fn(),
  react: vi.fn(),
  hitTest: vi.fn(() => null),
  isBusy: vi.fn(() => false),
  setIdleRendering: vi.fn(),
  update: vi.fn(),
  destroy: vi.fn(),
} as unknown as AvatarController;

type RuntimeInternals = {
  core: CoreClient;
  voice: VoiceInput;
  avatar: AvatarController;
};

let capturedPttHandler: ((e: { payload: { pressed: boolean } }) => void) | null = null;
type CursorPayload = { x: number; y: number; inside: boolean; gx: number; gy: number };
let capturedCursorHandler: ((e: { payload: CursorPayload }) => void) | null = null;
let state: StageStore;

beforeEach(() => {
  vi.resetAllMocks();
  capturedPttHandler = null;
  capturedCursorHandler = null;
  mockInvoke.mockReset();
  mockInvoke.mockImplementation(async (command: string) => command === "take_tool_confirmations" ? [] : undefined);
  mockStartDragging.mockClear();
  mockListen.mockImplementation((event: string, cb: unknown) => {
    if (event === "hotkey://ptt") capturedPttHandler = cb as (e: { payload: { pressed: boolean } }) => void;
    if (event === "stage://cursor") capturedCursorHandler = cb as (e: { payload: CursorPayload }) => void;
    return Promise.resolve(vi.fn());
  });
  state = {
    state: "idle",
    setState: vi.fn(),
    setMic: vi.fn(),
    setCaption: vi.fn(),
    setFps: vi.fn(),
    setAudio: vi.fn(),
    mic: { open: false, error: "" },
    debug: false,
  } as unknown as StageStore;
  (useStage.getState as ReturnType<typeof vi.fn>).mockReturnValue(state);
  mockSend.mockClear();
  mockVoice.pttUp.mockReturnValue(true);
  mockVoice.pttDown.mockResolvedValue(undefined);
  (state.setState as Mock).mockClear();
  (state.setMic as Mock).mockClear();
});

afterEach(() => {
  mockListen.mockReset();
});

describe("StageRuntime PTT release", () => {
  it("sets idle on silent PTT release (no audio captured)", () => {
    mockVoice.pttUp.mockReturnValue(false);
    const runtime = new StageRuntime("ws://127.0.0.1:8765/ws");
    const internals = runtime as unknown as RuntimeInternals;
    internals.core = mockCore;
    internals.voice = mockVoice;
    internals.avatar = mockAvatar;

    runtime.start();
    expect(capturedPttHandler).not.toBeNull();
    capturedPttHandler!({ payload: { pressed: false } });

    expect(mockVoice.pttUp).toHaveBeenCalled();
    expect(state.setMic).toHaveBeenCalled();
    expect(mockAvatar.setState).toHaveBeenCalledWith("idle");
    expect(state.setState).toHaveBeenCalledWith("idle");
    runtime.destroy();
  });

  it("sets thinking on PTT release when audio was captured", () => {
    mockVoice.pttUp.mockReturnValue(true);
    const runtime = new StageRuntime("ws://127.0.0.1:8765/ws");
    const internals = runtime as unknown as RuntimeInternals;
    internals.core = mockCore;
    internals.voice = mockVoice;
    internals.avatar = mockAvatar;

    runtime.start();
    capturedPttHandler!({ payload: { pressed: false } });

    expect(mockAvatar.setState).toHaveBeenCalledWith("thinking");
    expect(state.setState).toHaveBeenCalledWith("thinking");
    runtime.destroy();
  });

  it("delegates press to pttDown and syncs mic", async () => {
    const runtime = new StageRuntime("ws://127.0.0.1:8765/ws");
    const internals = runtime as unknown as RuntimeInternals;
    internals.core = mockCore;
    internals.voice = mockVoice;
    internals.avatar = mockAvatar;

    runtime.start();
    capturedPttHandler!({ payload: { pressed: true } });
    await mockVoice.pttDown.mock.results[0].value;

    expect(mockVoice.pttDown).toHaveBeenCalled();
    expect(state.setMic).toHaveBeenCalled();
    runtime.destroy();
  });
});

describe("StageRuntime native interaction contracts (#75)", () => {
  function running() {
    const runtime = new StageRuntime("ws://127.0.0.1:8765/ws");
    const internals = runtime as unknown as RuntimeInternals;
    internals.core = mockCore;
    internals.voice = mockVoice;
    internals.avatar = mockAvatar;
    runtime.start();
    return runtime;
  }

  it("routes taps only on visible avatar areas to click reactions", () => {
    const runtime = running();
    (mockAvatar.hitTest as Mock).mockReturnValueOnce("Head").mockReturnValueOnce(null);
    runtime.tap(64, 82);
    runtime.tap(11, 12);
    expect(mockAvatar.hitTest).toHaveBeenNthCalledWith(1, 64, 82);
    expect(mockAvatar.react).toHaveBeenCalledTimes(1);
    expect(mockAvatar.react).toHaveBeenCalledWith({ kind: "click", area: "Head" });
    runtime.destroy();
  });

  it("delegates drag initiation to the native Tauri window", async () => {
    const runtime = running();
    await runtime.startDrag();
    expect(mockStartDragging).toHaveBeenCalledOnce();
    runtime.destroy();
  });

  it("normalizes and clamps cursor gaze across screen boundaries", () => {
    const runtime = running();
    expect(capturedCursorHandler).not.toBeNull();
    capturedCursorHandler!({ payload: { x: 200, y: 90, inside: true, gx: 400, gy: 500 } });
    expect(mockAvatar.lookAt).toHaveBeenLastCalledWith(0, -0);
    capturedCursorHandler!({ payload: { x: 300, y: 140, inside: true, gx: 500, gy: 550 } });
    expect(mockAvatar.lookAt).toHaveBeenLastCalledWith(0.25, -0.2);
    capturedCursorHandler!({ payload: { x: 2000, y: -2000, inside: false, gx: 2400, gy: -1500 } });
    expect(mockAvatar.lookAt).toHaveBeenLastCalledWith(1, 1);
    capturedCursorHandler!({ payload: { x: -2000, y: 2000, inside: false, gx: -1600, gy: 2500 } });
    expect(mockAvatar.lookAt).toHaveBeenLastCalledWith(-1, -1);
    runtime.destroy();
  });

  it("keeps transparent pixels click-through, with hysteresis when leaving solid pixels", () => {
    vi.useFakeTimers();
    try {
      const runtime = running();
      (mockAvatar.hitTest as Mock).mockReturnValue("Head");
      capturedCursorHandler!({ payload: { x: 160, y: 80, inside: true, gx: 100, gy: 200 } });
      expect(mockInvoke).toHaveBeenCalledWith("set_click_through", { ignore: false });

      (mockAvatar.hitTest as Mock).mockReturnValue(null);
      capturedCursorHandler!({ payload: { x: 162, y: 82, inside: true, gx: 102, gy: 202 } });
      vi.advanceTimersByTime(30);
      (mockAvatar.hitTest as Mock).mockReturnValue("Head");
      capturedCursorHandler!({ payload: { x: 160, y: 80, inside: true, gx: 100, gy: 200 } });
      vi.advanceTimersByTime(60);
      expect(mockInvoke).not.toHaveBeenCalledWith("set_click_through", { ignore: true });

      (mockAvatar.hitTest as Mock).mockReturnValue(null);
      capturedCursorHandler!({ payload: { x: 162, y: 82, inside: true, gx: 102, gy: 202 } });
      vi.advanceTimersByTime(59);
      expect(mockInvoke).not.toHaveBeenCalledWith("set_click_through", { ignore: true });
      vi.advanceTimersByTime(1);
      expect(mockInvoke).toHaveBeenCalledWith("set_click_through", { ignore: true });
      runtime.destroy();
    } finally {
      vi.useRealTimers();
    }
  });

  it("stops speaking and sends barge_in before starting PTT when Option+Space is pressed", async () => {
    const runtime = running();
    (state as { state: string }).state = "speaking";
    vi.spyOn(runtime.playback, "isPlaying", "get").mockReturnValue(true);
    const stop = vi.spyOn(runtime.playback, "stop").mockReturnValue({
      playedUntilSeq: 3, playedMsInSeq: 75,
    });
    const clear = vi.spyOn(runtime.lipsync, "clear").mockImplementation(() => {});
    capturedPttHandler!({ payload: { pressed: true } });
    expect(stop).toHaveBeenCalledOnce();
    expect(clear).toHaveBeenCalled();
    expect(mockAvatar.setVisemes).toHaveBeenCalledWith({
      aa: 0, ih: 0, ou: 0, ee: 0, oh: 0,
    });
    expect(state.setState).toHaveBeenCalledWith("idle");
    expect(mockSend).toHaveBeenCalledWith("barge_in", {
      source: "ui", playedUntilSeq: 3, playedMsInSeq: 75,
    });
    expect(mockVoice.pttDown).toHaveBeenCalledOnce();
    const startOrder = mockVoice.pttDown.mock.invocationCallOrder[0];
    expect(stop.mock.invocationCallOrder[0]).toBeLessThan(startOrder);
    expect(clear.mock.invocationCallOrder[0]).toBeLessThan(startOrder);
    const visemeMock = mockAvatar.setVisemes as Mock;
    const visemeIndex = visemeMock.mock.calls.findIndex(([value]) =>
      JSON.stringify(value) === JSON.stringify({ aa: 0, ih: 0, ou: 0, ee: 0, oh: 0 }));
    const idleIndex = (state.setState as Mock).mock.calls.findIndex(([value]) => value === "idle");
    const bargeIndex = mockSend.mock.calls.findIndex(([event]) => event === "barge_in");
    expect(visemeMock.mock.invocationCallOrder[visemeIndex]).toBeLessThan(startOrder);
    expect((state.setState as Mock).mock.invocationCallOrder[idleIndex]).toBeLessThan(startOrder);
    expect(mockSend.mock.invocationCallOrder[bargeIndex]).toBeLessThan(startOrder);
    await mockVoice.pttDown.mock.results[0].value;
    runtime.destroy();
  });
});
