// node pose-clap.mjs <model.iki> --contactY=900 --sep=100 --depthPx=157 --wristDeg=50 --startL=... --startR=...
// Adds a palms-together clap to a rig whose shoulders and elbows are plain two-joint pivots.
//
// The resting illustration has the hands hanging at the sides. This script solves the two-bone arm
// chain for each side so the palm points (after palm-swap.mjs mirrors and bends them) meet at a
// chosen point on the chest, then stores those rotations on ParamClapReach and adds a forearm
// foreshortening warp on ParamClapDepth. Sleeves stay on the original shoulder/elbow pivots; the
// armpit patch is applied separately after rendering the reach pose.
import { readFileSync, writeFileSync } from "node:fs";
import { createRequire } from "node:module";
import { resolve as resolvePath } from "node:path";
import { pathToFileURL } from "node:url";
import { pruneUnreferencedTextures } from "./texture-cleanup.mjs";

const req = createRequire(resolvePath(process.env.IKI_REPO ?? "../iki") + "/packages/mcp/package.json");
const sharp = (await import(pathToFileURL(req.resolve("sharp")).href)).default;

const flags = Object.fromEntries(
  process.argv.slice(2)
    .filter((a) => a.startsWith("--"))
    .map((a) => {
      const [k, ...v] = a.slice(2).split("=");
      return [k, v.join("=")];
    })
);
const file = process.argv.slice(2).find((a) => !a.startsWith("--"));
if (!file) throw new Error("usage: pose-clap.mjs <model.iki> [--contactY=..] [--sep=..] [--depthPx=..] [--wristDeg=..] [--startL=..] [--startR=..]");

const contactY = +(flags.contactY ?? 900);
const sep = +(flags.sep ?? 100);
const depthPx = +(flags.depthPx ?? 157);
const wristDeg = +(flags.wristDeg ?? 50);
const model = JSON.parse(readFileSync(file, "utf8"));
const { width, height } = model.canvas;

// Extend both elbows to 170° (idempotent), keeping the auto-rig's degrees-per-unit slope.
for (const side of ["L", "R"]) {
  const p = model.parameters.find((q) => q.id === `ParamElbow${side}`);
  const d = model.deformers.find((q) => q.id === `forearmDeformer_${side}`);
  const b = d.bindings.find((q) => q.parameter === p.id && q.channel === "rotate");
  if (p.max < 170) {
    const slope = (b.to - b.from) / (p.max - p.min);
    b.to = b.from + slope * (170 - p.min);
    p.max = 170;
  }
  if (p.min > -170) {
    const slope = (b.to - b.from) / (p.max - p.min);
    b.from = b.from + slope * (-170 - p.min);
    p.min = -170;
  }
}

const PARAMS = ["ParamClapReach", "ParamClapDepth"];
for (const id of PARAMS) model.parameters = model.parameters.filter((p) => p.id !== id);
for (const d of model.deformers) {
  if (d.bindings) d.bindings = d.bindings.filter((b) => !PARAMS.includes(b.parameter));
}
model.parts = model.parts.filter((p) => !p.id.endsWith("_palm") && !p.id.startsWith("armpit_clap_"));
pruneUnreferencedTextures(model);
for (const p of model.parts) {
  if (p.warps) p.warps = p.warps.filter((w) => !PARAMS.includes(w.parameter));
  if (p.bindings) p.bindings = p.bindings.filter((b) => !PARAMS.includes(b.parameter));
}
for (const id of PARAMS) {
  model.parameters.push({
    id,
    name: id === "ParamClapReach" ? "Reach palms together" : "Clap forearm perspective",
    min: 0,
    max: 1,
    default: 0,
  });
}

const toCanvas = ({ x, y }) => [x + width / 2, height / 2 - y];
const sub = (a, b) => [a[0] - b[0], a[1] - b[1]];
const dir = ([x, y]) => Math.atan2(y, x);
const deg = (r) => ((r * 180) / Math.PI + 540) % 360 - 180;

// Where the palm point lands after palm-swap mirrors the hand about the wrist and bends it by wristDeg.
async function palmPoint(side) {
  const startRow = +(flags[`start${side}`] ?? 0);
  if (!startRow) throw new Error(`pose-clap: pass --start${side}=<crop row where the hand begins>`);
  const part = model.parts.find((p) => p.id === `forearm_${side}`);
  const tex = model.textures[part.texture.index];
  const atlas = Buffer.from(tex.source.split(",")[1], "base64");
  const meta = await sharp(atlas).metadata();
  const uv = part.texture.uv;
  const rect = {
    left: Math.round(uv.x * meta.width),
    top: Math.round(uv.y * meta.height),
    width: Math.round(uv.width * meta.width),
    height: Math.round(uv.height * meta.height),
  };
  const { data, info } = await sharp(atlas).extract(rect).ensureAlpha().raw().toBuffer({ resolveWithObject: true });
  const W = info.width, H = info.height;
  const at = (x, y) => (y * W + x) * 4;
  // Wrist axis: the centre of the opaque run just under the cuff/hand start row.
  let lo = W, hi = -1;
  for (let yy = startRow; yy < startRow + 12; yy++) {
    for (let x = 0; x < W; x++) {
      if (data[at(x, yy) + 3] > 128) {
        lo = Math.min(lo, x);
        hi = Math.max(hi, x);
      }
    }
  }
  const axis = (lo + hi) / 2;
  let px, py;
  if ("flat" in flags) {
    // A straight replacement hand (clap-hand.mjs) is centred on the wrist axis; its palm point is
    // halfway down the hand region.
    px = axis;
    py = startRow + 0.5 * (H - startRow);
  } else {
    const y = Math.round(0.89 * H);
    let x0 = W, x1 = -1;
    for (let x = 0; x < W; x++) {
      if (data[at(x, y) + 3] > 128) {
        if (x < x0) x0 = x;
        if (x > x1) x1 = x;
      }
    }
    px = (x0 + x1 + 1) / 2;
    py = y;
  }
  const dirSign = axis > W / 2 ? 1 : -1;
  const cos = Math.cos((wristDeg * Math.PI) / 180);
  const sin = Math.sin((dirSign * wristDeg * Math.PI) / 180);
  const X = axis - px, Y = py - startRow;
  const rx = cos * X - sin * Y;
  const ry = sin * X + cos * Y;
  const cropX = axis + rx;
  const cropY = startRow + ry;
  const left = width / 2 + part.transform.x - part.width / 2;
  const top = height / 2 - part.transform.y - part.height / 2;
  return [left + (cropX / W) * part.width, top + (cropY / H) * part.height];
}

for (const side of ["L", "R"]) {
  const outward = side === "L" ? -1 : 1;
  const shoulderJoint = model.deformers.find((d) => d.id === `armDeformer_${side}`);
  const elbowJoint = model.deformers.find((d) => d.id === `forearmDeformer_${side}`);
  const shoulder = toCanvas(shoulderJoint.pivot);
  const elbow = toCanvas(elbowJoint.pivot);
  const palm = await palmPoint(side);
  const contact = [width / 2 + (side === "L" ? 1 : -1) * sep / 2, contactY];
  const upper = sub(elbow, shoulder);
  const lower = sub(palm, elbow);
  const [x, y] = sub(contact, shoulder);
  const distance = Math.hypot(x, y);
  const u = Math.hypot(...upper);
  const l = Math.hypot(...lower);
  if (distance > u + l || distance < Math.abs(u - l)) {
    throw new Error(
      `The ${side} palm cannot reach the clap (d=${distance.toFixed(1)}, u=${u.toFixed(1)}, l=${l.toFixed(1)})`
    );
  }
  const along = (u * u - l * l + distance * distance) / (2 * distance);
  const across = outward * Math.sqrt(Math.max(0, u * u - along * along));
  const targetUpper = [(x * along - y * across) / distance, (y * along + x * across) / distance];
  const targetLower = sub([x, y], targetUpper);
  const shoulderTurn = dir(upper) - dir(targetUpper);
  const elbowTurn = dir(lower) - dir(targetLower) - shoulderTurn;
  shoulderJoint.bindings.push({ parameter: "ParamClapReach", channel: "rotate", from: 0, to: deg(shoulderTurn) });
  elbowJoint.bindings.push({ parameter: "ParamClapReach", channel: "rotate", from: 0, to: deg(elbowTurn) });
  console.log(
    side,
    "palm",
    palm.map((v) => v.toFixed(1)),
    "contact",
    contact,
    "shoulder",
    deg(shoulderTurn).toFixed(2),
    "elbow",
    deg(elbowTurn).toFixed(2)
  );

  // Forearm foreshortening: shorten toward the elbow while the hands rise in front of the chest.
  const part = model.parts.find((p) => p.id === `forearm_${side}`);
  const offsets = part.mesh.vertices.map((vertex, i) => {
    if (i % 2 === 0) return 0;
    const canvasY = height / 2 - part.transform.y - vertex * part.height;
    const amount = Math.max(0, Math.min(1, (canvasY - elbow[1]) / (1850 - elbow[1])));
    return (depthPx * amount) / part.height;
  });
  part.warps = [
    ...(part.warps ?? []),
    {
      parameter: "ParamClapDepth",
      keyforms: [
        { value: 0, offsets: offsets.map(() => 0) },
        { value: 1, offsets },
      ],
    },
  ];
}
writeFileSync(file, JSON.stringify(model));
