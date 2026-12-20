// node wave-front.mjs <model.iki> — run after clap-solve. Use the same wrist
// and sleeve as the clap, with a palm facing the viewer on the right arm.
import { readFileSync, writeFileSync } from "node:fs";
import { PNG } from "pngjs";
import { pruneUnreferencedTextures } from "./texture-cleanup.mjs";

const file = process.argv[2];
const model = JSON.parse(readFileSync(file, "utf8"));
const palm = "ParamWavePalmR",
  lift = "ParamWaveLiftR",
  depth = "ParamWaveDepthR",
  sway = "ParamWaveSwayR";
const controls = [palm, lift, depth, sway];
const id = "forearm_R_wave";
model.parts = model.parts.filter((p) => p.id !== id);
pruneUnreferencedTextures(model);
model.parameters = model.parameters.filter((p) => !controls.includes(p.id));
for (const name of controls) model.parameters.push({ id: name, name, min: name === sway ? -1 : 0, max: 1, default: 0 });
const elbow = model.deformers.find((d) => d.id === "forearmDeformer_R");
elbow.bindings = elbow.bindings.filter((b) => b.parameter !== lift);
elbow.bindings.push({ parameter: lift, channel: "rotate", from: 0, to: 195 });

const sleeve = model.parts.find((p) => p.id === "forearm_R_palm");
const arm = model.parts.find((p) => p.id === "forearm_R");
for (const part of [arm, sleeve]) {
  part.bindings = part.bindings.filter((b) => b.parameter !== palm);
  part.bindings.push({ parameter: palm, channel: "opacity", from: 1, to: 0 });
}
const wave = structuredClone(sleeve);
wave.id = id;
wave.order = Math.max(...model.parts.map((p) => p.order)) + 1;
wave.bindings = wave.bindings.filter((b) => b.parameter !== "ParamClapPalm" && b.parameter !== palm);
wave.bindings.push({ parameter: palm, channel: "opacity", from: 0, to: 1 });

const src = PNG.sync.read(readFileSync(new URL("./wave-palm.png", import.meta.url)));
const base = PNG.sync.read(Buffer.from(model.textures[sleeve.texture.index].source.split(",")[1], "base64"));
const { width: w, height: h } = base;
const wrist = Math.round(sleeve.mesh.uvs[5] * h);
function span(y) {
  let l = w,
    r = -1;
  for (let x = 0; x < w; x++)
    if (base.data[(y * w + x) * 4 + 3] > 128) {
      l = Math.min(l, x);
      r = Math.max(r, x);
    }
  if (r < l) throw Error("Missing wrist");
  return [(l + r + 1) / 2, r - l + 1];
}
const [axis, breadth] = span(wrist - 1);
const pad = 100,
  W = w + 2 * pad;
const image = new PNG({ width: W, height: h });
PNG.bitblt(base, image, 0, 0, w, wrist, pad, 0);
// The source is upright with its thumb on screen right. In the lowered
// forearm's local frame it needs a half-turn. Match the wrist width at the
// seam and ease to the drawing's proportions over the heel of the hand.
const [middle] = span(wrist + 35);
const tone = base.data.subarray((w * (wrist + 35) + Math.floor(middle)) * 4);
const gain = [237, 188, 170].map((value, c) => tone[c] / value);
for (let y = wrist; y < h; y++) {
  const t = (y - wrist) / (h - wrist);
  const sy = 1320 * (1 - t);
  const blend = Math.min(1, t / 0.22);
  const scale = (breadth / 298) * (1 - blend) + ((h - wrist) / 1410) * blend;
  for (let x = 0; x < W; x++) {
    // Sample the full source footprint. Single-pixel sampling loses the
    // thin finger contours as the hand moves between screen pixels.
    const sx = 480 - (x + 0.5 - pad - axis) / scale;
    if (sx < -3 || sx >= src.width + 3) continue;
    const b = 4 * (y * W + x),
      rgb = [0, 0, 0];
    let alpha = 0,
      count = 0;
    for (let row = Math.round(sy - 660 / (h - wrist)); row < Math.round(sy + 660 / (h - wrist)); row++) {
      for (let col = Math.round(sx - 0.5 / scale); col < Math.round(sx + 0.5 / scale); col++) {
        count++;
        if (col < 0 || col >= src.width || row < 0 || row >= src.height) continue;
        const a = 4 * (row * src.width + col),
          opacity = src.data[a + 3];
        for (let c = 0; c < 3; c++) rgb[c] += src.data[a + c] * opacity;
        alpha += opacity;
      }
    }
    if (!alpha) continue;
    for (let c = 0; c < 3; c++) image.data[b + c] = Math.min(255, Math.round((rgb[c] / alpha) * gain[c]));
    image.data[b + 3] = Math.round(alpha / count);
  }
}
wave.texture.index = model.textures.length;
model.textures.push({ source: "data:image/png;base64," + PNG.sync.write(image).toString("base64") });

// Keep a continuous wrist row. Only the hand beyond it turns with the
// greeting, with a little follow-through after each elbow reversal.
const k = w / W;
wave.width /= k;
const verts = wave.mesh.vertices;
const center = (axis + pad) / W - 0.5;
for (let i = 0; i < verts.length; i += 2) {
  if (i >= 4) verts[i] = center + ((i % 4 === 0 ? -1 : 1) * 142) / wave.width;
  wave.mesh.uvs[i] = verts[i] + 0.5;
}
const fx = wave.transform.x + center * wave.width - elbow.pivot.x;
const fy = wave.transform.y + verts[5] * wave.height - elbow.pivot.y;
for (const warp of wave.warps)
  for (const key of warp.keyforms) {
    // Follow the clap wrist when a greeting is interrupted. The palm stays
    // facing out until the clap drawing takes over.
    const turn = warp.parameter === "ParamClapReach" ? Math.min(1, key.value / 0.4) : 0;
    key.offsets = verts.map((u, i) => {
      if (i < 4) return 0;
      if (i % 2) return key.offsets[5];
      return key.offsets[4] * k - (i >= 8 ? 0.4 * turn * (u - center) : 0);
    });
  }
const zeros = verts.map(() => 0);
// Foreshorten and narrow the hand as it turns toward the viewer.
const edgeOn = verts.map((u, i) => (i < 8 || i % 2 ? 0 : -0.48 * (u - center)));
wave.warps.push({
  parameter: lift,
  keyforms: [
    { value: 0, offsets: zeros },
    { value: 0.19, offsets: edgeOn },
    { value: 0.75, offsets: zeros },
  ],
});
const shorten = verts.map((_, i) => (i < 4 ? 0 : -0.53 * (i % 2 ? fy / wave.height : fx / wave.width)));
wave.warps.push({
  parameter: depth,
  keyforms: [
    { value: 0, offsets: zeros },
    { value: 1, offsets: shorten },
  ],
});
wave.warps.push({
  parameter: sway,
  keyforms: [-1, 0, 1].map((value) => {
    const a = (value * 9 * Math.PI) / 180;
    const offsets = verts.map((_, i) => {
      if (i < 8) return 0;
      const j = i - (i % 2),
        x = (verts[j] - center) * wave.width,
        y = (verts[j + 1] - verts[5]) * wave.height;
      return i % 2
        ? (x * Math.sin(a) + y * (Math.cos(a) - 1)) / wave.height
        : (x * (Math.cos(a) - 1) - y * Math.sin(a)) / wave.width;
    });
    return { value, offsets };
  }),
});
// Reze's sleeveless top exposes the same small triangle as the clap lift.
const seam = model.parts.find((p) => p.id === "armpit_clap_lift_R");
model.parts = model.parts.filter((p) => p.id !== "armpit_wave_R");
if (seam) {
  const patch = structuredClone(seam);
  patch.id = "armpit_wave_R";
  patch.warps[0].parameter = lift;
  model.parts.push(patch);
}
model.parts.push(wave);
writeFileSync(file, JSON.stringify(model));
