import { beforeEach, describe, expect, it } from "vitest";
import { useStage } from "./stage";

const initial = useStage.getState();

beforeEach(() => {
  useStage.setState(initial, true);
});

describe("stage store updaters", () => {
  it("updates core connectivity and avatar state", () => {
    useStage.getState().setCore(true);
    useStage.getState().setState("speaking");
    expect(useStage.getState()).toMatchObject({ core: true, state: "speaking" });
  });

  it("updates the caption", () => {
    useStage.getState().setCaption("Hello there");
    expect(useStage.getState().caption).toBe("Hello there");
  });

  it("rounds non-eos latency marks and accumulates them", () => {
    useStage.getState().mark("stt_final", 12.6);
    useStage.getState().mark("llm_first_token", 34.4);
    expect(useStage.getState().latency).toEqual({ stt_final: 13, llm_first_token: 34 });
  });

  it("starts a new latency table when the eos mark arrives", () => {
    useStage.getState().mark("stt_final", 12.6);
    useStage.getState().mark("llm_first_token", 34.4);
    useStage.getState().mark("eos", 56.7);
    expect(useStage.getState().latency).toEqual({ eos: 56.7 });
  });

  it("merges partial microphone updates without dropping other fields", () => {
    useStage.getState().setMic({ open: true, level: 0.7 });
    expect(useStage.getState().mic).toMatchObject({
      mode: "ptt", muted: false, open: true, level: 0.7, voiced: false, label: "", error: "",
    });
    useStage.getState().setMic({ muted: true });
    expect(useStage.getState().mic).toMatchObject({ open: true, level: 0.7, muted: true });
  });

  it("toggles the debug overlay", () => {
    const before = useStage.getState().debug;
    useStage.getState().toggleDebug();
    expect(useStage.getState().debug).toBe(!before);
  });

  it("keeps the previous FPS tier when an update omits it", () => {
    useStage.getState().setFps(60, "high");
    useStage.getState().setFps(30);
    expect(useStage.getState()).toMatchObject({ fps: 30, tier: "high" });
    useStage.getState().setFps(24, "low");
    expect(useStage.getState()).toMatchObject({ fps: 24, tier: "low" });
  });
});
