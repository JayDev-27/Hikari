import { expect, it } from "vitest";
import { Turn, depthPose } from "./turn";

it("eyes lead the head, shoulders catch up and tiny glances leave the torso still", () => {
  const t = new Turn();
  t.step(1 / 30, 1, 0.4, 0, 0);
  expect(t.eyeX).toBeGreaterThan(t.headX);
  expect(t.headX).toBeGreaterThan(t.torso);
  expect(t.torso).toBe(0);
  for (let i = 0; i < 60; i++) t.step(1 / 30, 1, 0.4, 0, 0);
  expect(t.torso).toBeCloseTo(0.86, 2);
  for (let i = 0; i < 60; i++) t.step(1 / 30, 0.1, 0, 0, 0);
  expect(t.torso).toBeCloseTo(0, 2);
});

it("tapers head travel during contact gestures and keeps sleeping eyes at rest", () => {
  const t = new Turn();
  for (let i = 0; i < 120; i++) t.step(1 / 30, 1, 1, 1, 0);
  expect(t.eyeY).toBe(0);
  expect(t.headX).toBe(0);
  expect(depthPose(30, -30, 1).HikariDepthTurn).toBe(0);
  expect(depthPose(30, -30, 0).HikariDepthY).toBeCloseTo(-1);
  expect(depthPose(-30, 0, 0).HikariDepthTurn).toBeCloseTo(1);
  expect(depthPose(0, 0, 0).HikariDepthTurn).toBe(0);
});
