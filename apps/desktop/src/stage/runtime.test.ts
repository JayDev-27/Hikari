import { describe, expect, it, vi, beforeEach, afterEach } from "vitest";
import type { Mock } from "vitest";

vi.hoisted(() => {
  const w = globalThis as unknown as Record<string, unknown>;
  w.window = {
    __TAURI_INTERNALS__: {},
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
let state: StageStore;

beforeEach(() => {
  vi.resetAllMocks();
  capturedPttHandler = null;
  mockListen.mockImplementation((event: string, cb: unknown) => {
    if (event === "hotkey://ptt") capturedPttHandler = cb as (e: { payload: { pressed: boolean } }) => void;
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
