// After palm-swap.mjs with straight palms, solve shoulder → elbow → wrist in canvas pixels.
// Keep each shoulder on its measured seam. Aim the forearm at the wrist and shorten it
// along its own axis. The hand turns separately as the arms rise, with no baked wrist cut.
import { readFileSync, writeFileSync } from "node:fs";
import { PNG } from "pngjs";

const [file, ...args] = process.argv.slice(2);
const flags = Object.fromEntries(args.map((arg) => arg.slice(2).split("=")));
const model = JSON.parse(readFileSync(file, "utf8"));
const { width, height } = model.canvas;
const rad = Math.PI / 180;
const canvas = ({ x, y }) => [width / 2 + x, height / 2 - y];
const sub = ([x, y], [u, v]) => [x - u, y - v];
const dir = ([x, y]) => Math.atan2(y, x);
const rotate = ([x, y], a) => [x * Math.cos(a) - y * Math.sin(a), x * Math.sin(a) + y * Math.cos(a)];
function bind(joint, angle) {
  joint.bindings = joint.bindings.filter((b) => b.parameter !== "ParamClapReach");
  joint.bindings.push({ parameter: "ParamClapReach", channel: "rotate", from: 0, to: angle / rad });
}
function warp(parameter, offsets) {
  return {
    parameter,
    keyforms: [
      { value: 0, offsets: offsets.map(() => 0) },
      { value: 1, offsets },
    ],
  };
}

const wave = "ParamClapWaveR";
model.parameters = model.parameters.filter((p) => p.id !== wave);
model.parameters.push({ id: wave, name: "Wave to clap", min: 0, max: 1, default: 0 });
// Extra shortening as the forearms point at the viewer, in canvas pixels.
// This recedes before contact, leaving just the solved depth at the chest.
const arc = [
  [0, 0],
  [0.2, 22],
  [0.4, 65],
  [0.6, 115],
  [0.75, 127],
  [0.85, 101],
  [0.95, 38],
  [1, 0],
];

for (const side of ["L", "R"]) {
  const fore = model.parts.find((p) => p.id === "forearm_" + side);
  const twin = model.parts.find((p) => p.id === fore.id + "_palm");
  const shoulder = model.deformers.find((d) => d.id === "armDeformer_" + side);
  const elbow = model.deformers.find((d) => d.id === "forearmDeformer_" + side);
  const start = Number(flags["start" + side]);
  const turn = Number(flags["shoulder" + side]) * rad;
  const sign = side === "L" ? 1 : -1;
  const {
    data,
    width: w,
    height: h,
  } = PNG.sync.read(Buffer.from(model.textures[twin.texture.index].source.split(",")[1], "base64"));
  let lo = w,
    hi = -1;
  for (let x = 0; x < w; x++)
    if (data[((start - 1) * w + x) * 4 + 3] > 128) {
      lo = Math.min(lo, x);
      hi = x;
    }
  if (lo >= hi || !Number.isFinite(turn)) throw new Error("Invalid wrist or shoulder for " + side);
  // The mesh starts at the elbow, partway down the arm texture. The wrist
  // row is relative to the *texture*, not a fraction of the remaining mesh.
  const axis = (lo + hi + 1) / (2 * w);
  const wrist = start / h;
  const S = canvas(shoulder.pivot),
    E = canvas(elbow.pivot);
  const F = sub(
    [
      width / 2 + twin.transform.x + (axis - 0.5) * twin.width,
      height / 2 - twin.transform.y + (wrist - 0.5) * twin.height,
    ],
    E,
  );
  const upper = rotate(sub(E, S), -turn);
  const target = [width / 2 + (sign * Number(flags.sep)) / 2, Number(flags.wristY)];
  const lower = sub(sub(target, S), upper);
  const shrink = 1 - Math.hypot(...lower) / Math.hypot(...F);
  if (!(shrink >= 0 && shrink < 1)) throw new Error("Unreachable wrist for " + side);
  const angle = Math.atan2(Math.sin(dir(F) - dir(lower)), Math.cos(dir(F) - dir(lower)));
  bind(shoulder, turn);
  bind(elbow, angle - turn);
  if (side === "R") {
    elbow.bindings = elbow.bindings.filter((b) => b.parameter !== wave);
    elbow.bindings.push({ parameter: wave, channel: "rotate", from: 0, to: 360 });
  }
  // The raised hands pass in front of the upper arms and side locks.
  twin.order = side === "L" ? 27 : 28;

  // Match the hanging fingers' direction at the swap. After that the
  // wrist turns gradually, with the heel anchored to the same wrist row.
  const initial = Number(flags["swing" + side] ?? 0) * rad;
  for (const part of [fore, twin]) {
    const palm = part === twin;
    const uv = part.texture.uv;
    const top = (part.mesh.uvs[1] - uv.y) / uv.height;
    const vertices = [],
      uvs = [],
      indices = [],
      depth = [],
      bend = [],
      entry = [];
    const rows = palm ? [top, wrist, wrist + 0.3 * (1 - wrist), 1] : [top, wrist, 1];
    // A narrow strip round the hand keeps the outside of the bend from
    // folding back on itself. The upper segment still covers the full elbow.
    const half = 68 / part.width;
    const tilt = sign * (Math.PI - Number(flags.lean ?? 7) * rad) + angle;
    for (const [i, v] of rows.entries()) {
      for (const u of palm && i ? [Math.max(0, axis - half), Math.min(1, axis + half)] : [0, 1]) {
        vertices.push(u - 0.5, 0.5 - v);
        uvs.push(uv.x + u * uv.width, uv.y + v * uv.height);
        depth.push(i ? (-shrink * F[0]) / part.width : 0, i ? (shrink * F[1]) / part.height : 0);
        const offset = [(u - axis) * part.width, (v - wrist) * part.height];
        const [dx, dy] = sub(rotate(offset, tilt), offset);
        const [ex, ey] = sub(rotate(offset, initial), offset);
        entry.push(i >= 2 ? ex / part.width : 0, i >= 2 ? -ey / part.height : 0);
        bend.push(i >= 2 ? dx / part.width : 0, i >= 2 ? -dy / part.height : 0);
      }
      const k = i * 2;
      if (i) indices.push(k, k + 1, k - 2, k - 2, k + 1, k - 1);
    }
    part.mesh = { vertices, uvs, indices };
    part.warps = [warp("ParamClapDepth", depth)];
    const length = Math.hypot(...F);
    part.warps.push({
      parameter: "ParamClapReach",
      keyforms: arc.map(([value, extra]) => ({
        value,
        offsets: bend.map((delta, i) => {
          const axis = i % 2 ? F[1] / part.height : -F[0] / part.width;
          const blend = Math.max(0, Math.min(1, (value - 0.2) / 0.4));
          const turn = entry[i] * (1 - blend) + delta * value * blend;
          return (palm && value ? turn : 0) + (i < 4 ? 0 : (extra * axis) / length);
        }),
      })),
    });
  }
}
// Reze's cut upper arms uncover the sides of her collar during the spread,
// well before the contact patches reach their full width. Tuck the top edge
// under the shirt and the outer edge under the arm. Collapse at rest.
if (flags.shoulders === "reze") {
  for (const [side, x0, x1, y0] of [
    ["R", 255, 352, 603],
    ["L", 743, 839, 613],
  ]) {
    const id = "armpit_clap_lift_" + side;
    const right = side === "R";
    model.parts = model.parts.filter((p) => p.id !== id);
    const vertices = [
      right ? 0.16 : -0.5,
      0.5,
      right ? 0.5 : -0.18,
      0.5,
      -0.5,
      right ? -0.33 : -0.5,
      0.5,
      right ? -0.5 : -0.33,
    ];
    const collapsed = vertices.map((v, i) => (i < 4 ? 0 : vertices[i - 4] - v));
    model.parts.push({
      id,
      width: x1 - x0,
      height: 740 - y0,
      transform: { x: (x0 + x1 - width) / 2, y: (height - 740 - y0) / 2 },
      deformer: "bodyWarp",
      order: 0.9,
      color: [0.944, 0.773, 0.71, 1],
      mesh: { vertices, uvs: [0, 0, 1, 0, 0, 1, 1, 1], indices: [0, 2, 1, 1, 2, 3] },
      warps: [
        {
          parameter: "ParamClapReach",
          keyforms: [
            { value: 0, offsets: collapsed },
            { value: 0.13, offsets: vertices.map(() => 0) },
          ],
        },
      ],
    });
  }
}
writeFileSync(file, JSON.stringify(model));
