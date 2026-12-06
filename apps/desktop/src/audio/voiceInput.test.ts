import { describe, expect, it, vi } from "vitest";
import type { CoreClient } from "../core/client";
import { VoiceInput } from "./voiceInput";

const ctx = {} as unknown as AudioContext;

function makeCore(): CoreClient {
  return { send: vi.fn() } as unknown as CoreClient;
}

describe("VoiceInput.pttUp", () => {
  vi.useFakeTimers();

  it("returns false when no audio sent", () => {
    const core = makeCore();
    const voiceInput = new VoiceInput(core, ctx, "ptt");

    expect(voiceInput.pttUp()).toBe(false);
    expect(core.send).not.toHaveBeenCalledWith("turn.end", {
      reason: "push_to_talk",
    });
  });

  it("returns true and sends turn.end when audio sent", () => {
    const core = makeCore();
    const voiceInput = new VoiceInput(core, ctx, "ptt");
    (voiceInput as unknown as { streaming: boolean; seq: number }).streaming = true;
    (voiceInput as unknown as { seq: number }).seq = 1;

    expect(voiceInput.pttUp()).toBe(true);
    expect(core.send).toHaveBeenCalledWith("turn.end", { reason: "push_to_talk" });
  });

  it("returns false when not streaming", () => {
    const core = makeCore();
    const voiceInput = new VoiceInput(core, ctx, "ptt");

    expect(voiceInput.pttUp()).toBe(false);
    expect(core.send).not.toHaveBeenCalled();
  });
});
