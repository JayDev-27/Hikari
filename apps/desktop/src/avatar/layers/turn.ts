import type { IkiModel } from "@ikijs/format";
import { critStep } from "./life";

/** Glances first move the eyes. Only sustained, off-centre targets recruit the shoulders. */
export class Turn {
  eyeX = 0;
  eyeY = 0;
  headX = 0;
  headY = 0;
  torso = 0;
  private vx = 0;
  private vy = 0;
  private twist = 0;

  step(dt: number, x: number, y: number, asleep: number, gesture: number) {
    dt = Number.isFinite(dt) ? Math.min(0.1, Math.max(0, dt)) : 0;
    const awake = 1 - asleep;
    const reach = awake * (1 - 0.8 * gesture);
    const k = 1 - Math.exp(-dt * (5 + 22 * awake));
    this.eyeX += (x * awake - this.eyeX) * k;
    this.eyeY += (y * awake - this.eyeY) * k;
    const speed = 4 + 10 * awake;
    [this.headX, this.vx] = critStep(this.headX, this.vx, x * reach, speed, dt);
    [this.headY, this.vy] = critStep(this.headY, this.vy, y * reach, speed, dt);
    const twist = Math.sign(this.headX) * Math.max(0, Math.abs(this.headX) - 0.14);
    [this.torso, this.twist] = critStep(this.torso, this.twist, twist * reach, 7, dt);
  }
}

// In model pixels at 30 degrees. The smaller neck excursions keep the collar covered.
// Lu already has authored head travel. His bindings must remain untouched.
const travel: Record<string, [number, number]> = {
  makima: [16, 15], reze: [14, 12], rize: [11, 10], "cheng-xiaoshi": [17, 18], "lu-guang": [0, 0],
};

/** Attach the face, hair and eyes to one moving neck pivot, preserving each child mesh's authored parallax. */
export function bindDepth(model: IkiModel, id: string): boolean {
  const head = model.deformers?.find(d => d.id === "headDeformer");
  if (!Object.hasOwn(travel, id) || !head || head.kind === "warp" || model.canvas.height !== 4096) return false;
  if (model.parameters.some(p => p.id.startsWith("HikariDepth"))) return false;
  const [x, y] = travel[id];
  const bindings = head.bindings ??= [];
  for (const [name, channel, range] of [["X", "translateX", x], ["Y", "translateY", y]] as const) {
    if (!range || bindings.some(b => b.parameter === "ParamAngle" + name && b.channel === channel)) continue;
    const parameter = "HikariDepth" + name;
    model.parameters.push({ id: parameter, name: parameter, min: -1, max: 1, default: 0 });
    bindings.push({ parameter, channel, from: -range, to: range });
  }
  // Foreshorten in either direction with the same cosine response. The face is round,
  // so only a fraction of a flat plane's projected width is lost.
  model.parameters.push({ id: "HikariDepthTurn", name: "Turn", min: 0, max: 1, default: 0 });
  bindings.push({ parameter: "HikariDepthTurn", channel: "scaleX", from: 0, to: -0.042 });
  return true;
}

export function depthPose(yaw: number, pitch: number, gesture: number) {
  const amount = 1 - gesture;
  const radians = Math.min(30, Math.abs(yaw)) * Math.PI / 180;
  return {
    HikariDepthX: amount * Math.sin(yaw * Math.PI / 180) * 2,
    HikariDepthY: amount * Math.sin(pitch * Math.PI / 180) * 2,
    HikariDepthTurn: amount * (1 - Math.cos(radians)) / (1 - Math.cos(Math.PI / 6)),
  };
}
