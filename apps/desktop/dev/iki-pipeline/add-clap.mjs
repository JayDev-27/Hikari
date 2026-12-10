// node add-clap.mjs <model.iki> <chestY> [gapPx=22] [maxShoulderDeg=8]
// Calibrates shoulder-safe 2-bone IK (ParamClap 0->1) and forearm foreshortening (ParamClapDepth 0->1)
// so both palms meet at chest height on the midline without tearing shoulders or crossing forearms.
// Rerunnable: replaces any previous ParamClap / ParamClapDepth parameters, bindings, and warps.
import { readFileSync, writeFileSync } from "node:fs";
import { createRequire } from "node:module";
import { pathToFileURL } from "node:url";
import { resolve } from "node:path";

const req = createRequire(resolve(process.env.IKI_REPO ?? "../iki") + "/packages/mcp/package.json");
const sharp = (await import(pathToFileURL(req.resolve("sharp")).href)).default;

const [file, chestYS = "860", gapPxS = "22", maxShoulderS = "8"] = process.argv.slice(2);
if (!file) {
  console.error("Usage: node add-clap.mjs <model.iki> <chestY> [gapPx=22] [maxShoulderDeg=8]");
  process.exit(1);
}
const chestY = +chestYS;
const gapPx = +gapPxS;
const maxShoulderDeg = +maxShoulderS;

const model = JSON.parse(readFileSync(file, "utf8"));
const { width, height } = model.canvas;

const CLAP_ID = "ParamClap";
const DEPTH_ID = "ParamClapDepth";
model.parameters = model.parameters.filter((p) => p.id !== CLAP_ID && p.id !== DEPTH_ID);
model.parameters.push({ id: CLAP_ID, name: "Chest clap", min: 0, max: 1, default: 0 });
model.parameters.push({ id: DEPTH_ID, name: "Clap forearm perspective", min: 0, max: 1, default: 0 });

const toCanvas = ({ x, y }) => [x + width / 2, height / 2 - y];
const subtract = ([ax, ay], [bx, by]) => [ax - bx, ay - by];
const direction = ([x, y]) => Math.atan2(y, x);
const degrees = (radians) => ((radians * 180 / Math.PI + 540) % 360) - 180;

const atlasCache = new Map();
const getAtlas = async (index) => {
  if (!atlasCache.has(index)) {
    const buf = Buffer.from(model.textures[index].source.split(",")[1], "base64");
    atlasCache.set(index, { buf, meta: await sharp(buf).metadata() });
  }
  return atlasCache.get(index);
};

async function measurePalm(part) {
  const { buf, meta } = await getAtlas(part.texture.index);
  const uv = part.texture.uv;
  const rect = {
    left: Math.round(uv.x * meta.width),
    top: Math.round(uv.y * meta.height),
    width: Math.round(uv.width * meta.width),
    height: Math.round(uv.height * meta.height),
  };
  const { data, info } = await sharp(buf).extract(rect).ensureAlpha().raw().toBuffer({ resolveWithObject: true });
  let minY = info.height, maxY = 0;
  for (let y = 0; y < info.height; y++) {
    for (let x = 0; x < info.width; x++) {
      if (data[(y * info.width + x) * 4 + 3] > 128) {
        if (y < minY) minY = y;
        if (y > maxY) maxY = y;
      }
    }
  }
  const palmCropY = Math.round(minY + 0.85 * (maxY - minY));
  let sumX = 0, cnt = 0;
  for (let y = Math.max(0, palmCropY - 10); y <= Math.min(info.height - 1, palmCropY + 10); y++) {
    for (let x = 0; x < info.width; x++) {
      if (data[(y * info.width + x) * 4 + 3] > 128) {
        sumX += x;
        cnt++;
      }
    }
  }
  const palmCropX = cnt ? sumX / cnt : info.width / 2;
  return [
    width / 2 + part.transform.x + (palmCropX / info.width - 0.5) * part.width,
    height / 2 - part.transform.y - (0.5 - palmCropY / info.height) * part.height,
  ];
}

for (const { side, contactX, outward } of [
  { side: "R", contactX: width / 2 - gapPx, outward: 1 },
  { side: "L", contactX: width / 2 + gapPx, outward: -1 },
]) {
  const shoulderJoint = model.deformers.find(({ id }) => id === `armDeformer_${side}`);
  const elbowJoint = model.deformers.find(({ id }) => id === `forearmDeformer_${side}`);
  const part = model.parts.find(({ id }) => id === `forearm_${side}`);
  if (!shoulderJoint || !elbowJoint || !part) continue;

  shoulderJoint.bindings = (shoulderJoint.bindings ?? []).filter((b) => b.parameter !== CLAP_ID);
  elbowJoint.bindings = (elbowJoint.bindings ?? []).filter((b) => b.parameter !== CLAP_ID);
  part.warps = (part.warps ?? []).filter((w) => w.parameter !== DEPTH_ID && w.parameter !== CLAP_ID);

  const shoulder = toCanvas(shoulderJoint.pivot);
  const elbow = toCanvas(elbowJoint.pivot);
  const palm = await measurePalm(part);

  const upper = subtract(elbow, shoulder);
  const lower = subtract(palm, elbow);
  const l = Math.hypot(...lower);

  // Keep upper arm near the side (maxShoulderDeg outward) so shoulders never tear.
  // In canvas Y-down, counter-clockwise Iki rotate moves R outward when negative, L outward when positive.
  const shoulderTurn = -outward * maxShoulderDeg;
  const rad = (-shoulderTurn * Math.PI) / 180; // canvas Y-down clockwise
  const cos = Math.cos(rad), sin = Math.sin(rad);
  const rotatedUpper = [upper[0] * cos - upper[1] * sin, upper[0] * sin + upper[1] * cos];
  const elbowAtContact = [shoulder[0] + rotatedUpper[0], shoulder[1] + rotatedUpper[1]];

  const targetLower = subtract([contactX, chestY], elbowAtContact);
  const targetDist = Math.hypot(...targetLower);
  const elbowTurn = degrees(direction(lower) - direction(targetLower) - (shoulderTurn * Math.PI) / 180);

  shoulderJoint.bindings.push({ parameter: CLAP_ID, channel: "rotate", from: 0, to: shoulderTurn });
  elbowJoint.bindings.push({ parameter: CLAP_ID, channel: "rotate", from: 0, to: elbowTurn });

  // Foreshorten the forearm at contact so the palm stops right at [contactX, chestY],
  // plus ParamClapDepth for perspective during the rise.
  const contactForeshorten = Math.max(0, l - targetDist);
  const elbowY = elbow[1];
  let maxY = elbowY + 1;
  for (let i = 1; i < part.mesh.vertices.length; i += 2) {
    const cy = height / 2 - part.transform.y - part.mesh.vertices[i] * part.height;
    if (cy > maxY) maxY = cy;
  }
  const span = Math.max(1, maxY - elbowY);

  const makeWarpOffsets = (px) =>
    part.mesh.vertices.map((vertex, i) => {
      if (i % 2 === 0) return 0;
      const canvasY = height / 2 - part.transform.y - vertex * part.height;
      const amount = Math.max(0, Math.min(1, (canvasY - elbowY) / span));
      return (px * amount) / part.height;
    });

  if (contactForeshorten > 1) {
    const cOffsets = makeWarpOffsets(contactForeshorten);
    part.warps.push({
      parameter: CLAP_ID,
      keyforms: [
        { value: 0, offsets: cOffsets.map(() => 0) },
        { value: 1, offsets: cOffsets },
      ],
    });
  }

  const dOffsets = makeWarpOffsets(140);
  part.warps.push({
    parameter: DEPTH_ID,
    keyforms: [
      { value: 0, offsets: dOffsets.map(() => 0) },
      { value: 1, offsets: dOffsets },
    ],
  });

  console.log(`${file} ${side}: palm=[${palm.map(Math.round)}] -> [${contactX},${chestY}], shoulderTurn=${shoulderTurn}°, elbowTurn=${elbowTurn.toFixed(1)}°, foreshorten=${contactForeshorten.toFixed(1)}px`);
}

writeFileSync(file, JSON.stringify(model));
