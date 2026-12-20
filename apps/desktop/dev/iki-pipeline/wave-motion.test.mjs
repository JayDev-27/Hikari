import { readFileSync } from "node:fs";
import { landParts } from "@ikijs/engine";
import { loadIkiModel } from "@ikijs/format";
import { describe, expect, it } from "vitest";
import { GESTURES, resolveGesture, captureArmOffsets, blendTimedArmPose } from "../../src/avatar/iki/gestures";

describe.each(["Makima", "Reze", "Rize"])("%s greeting", (name) => {
  const model = loadIkiModel(
    readFileSync(new URL(`../../../../characters/${name.toLowerCase()}/model/${name}.iki`, import.meta.url), "utf8"),
  );
  const gesture = resolveGesture("wave", 150, -170, 170, (id) => model.parameters.some((p) => p.id === id));
  const wave = GESTURES[gesture].pose;
  const part = (id) => model.parts.find((p) => p.id === id);
  const hand = "forearm_R_wave";
  it("shows the open hand in front of the upper arm and hair", () => {
    const visible = wave(0.5).ParamWavePalmR ? hand : "forearm_R";
    expect(part(visible).order).toBeGreaterThan(Math.max(part("arm_R").order, part("hair_side_R").order));
    expect(visible).toBe(hand);
  });
  it("raises the palm inside the frame and keeps the fingers above the wrist", () => {
    for (let i = 0; i <= 120; i++) {
      const t = i / 120,
        p = wave(t);
      if (!p.ParamWavePalmR) continue;
      const points = landParts(model, p, [hand]).get(hand);
      const { indices } = part(hand).mesh;
      for (let k = 0; k < indices.length; k += 3) {
        const a = 2 * indices[k],
          b = 2 * indices[k + 1],
          c = 2 * indices[k + 2];
        const area =
          (points[b] - points[a]) * (points[c + 1] - points[a + 1]) -
          (points[c] - points[a]) * (points[b + 1] - points[a + 1]);
        expect(area).toBeGreaterThan(0);
      }
      const x = (points[12] + points[14]) / 2;
      expect(Math.abs(x)).toBeLessThan(590);
      if (t >= 0.25 && t <= 0.75) {
        expect(x).toBeLessThan(-165);
        expect(points[13] + points[15]).toBeGreaterThan(points[5] + points[7] + 350);
      }
    }
  });
  it("carries the waving wrist into a clap without dropping the arm", () => {
    const start = wave(0.45),
      from = captureArmOffsets({}, start);
    const clap = GESTURES["clap-reach"].pose;
    let previous = landParts(model, start, [hand]).get(hand);
    for (let i = 0; i <= 60; i++) {
      const t = i / 300;
      const p = blendTimedArmPose(clap(t), from, t);
      const id = p.ParamWavePalmR ? hand : "forearm_R_palm";
      const v = landParts(model, p, [id]).get(id);
      expect(
        Math.hypot((v[4] + v[6] - previous[4] - previous[6]) / 2, (v[5] + v[7] - previous[5] - previous[7]) / 2),
      ).toBeLessThan(35);
      previous = v;
    }
  });
});
