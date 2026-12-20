// node clap-hand.mjs <Cheng clap-hand.png> <model.iki> <side> <startRow> <out.png> [r,g,b]
// Build a flat, fingers-together clap hand for one forearm crop from Cheng Xiaoshi's painted
// clap-hand drawing, recoloured to this character's skin. The output has the same width/height
// as the forearm's texture crop, with the wrist at <startRow>, so palm-swap.mjs --handL/--handR
// can line it up on the wrist exactly like the painted hand. Cheng's painted sleeve cuff is
// cropped off so it cannot rotate into a stray cuff piece at the wrist.
import { readFileSync, writeFileSync } from "node:fs";
import { createRequire } from "node:module";
import { resolve as resolvePath } from "node:path";
import { pathToFileURL } from "node:url";
import { measureOpaqueBounds, parseStartRow, validateHandBounds } from "./clap-hand-bounds.mjs";

const req = createRequire(resolvePath(process.env.IKI_REPO ?? "../iki") + "/packages/mcp/package.json");
const sharp = (await import(pathToFileURL(req.resolve("sharp")).href)).default;

const [sourceHand, modelFile, side, startS, outFile, colorS] = process.argv.slice(2);
if (!outFile) throw new Error("usage: clap-hand.mjs <Cheng clap-hand.png> <model.iki> <L|R> <startRow> <out.png> [r,g,b]");
if (side !== "L" && side !== "R") throw new Error(`Invalid side ${JSON.stringify(side)}: expected L or R.`);
const model = JSON.parse(readFileSync(modelFile, "utf8"));
const fore = model.parts.find((p) => p.id === `forearm_${side}`);
if (!fore) throw new Error(`Model ${modelFile} has no forearm_${side} part.`);
const atlas = Buffer.from(model.textures[fore.texture.index].source.split(",")[1], "base64");
const meta = await sharp(atlas).metadata();
const uv = fore.texture.uv;
const rect = {
  left: Math.round(uv.x * meta.width),
  top: Math.round(uv.y * meta.height),
  width: Math.round(uv.width * meta.width),
  height: Math.round(uv.height * meta.height),
};
const { data, info } = await sharp(atlas).extract(rect).ensureAlpha().raw().toBuffer({ resolveWithObject: true });
const W = info.width, H = info.height, at = (x, y) => (y * W + x) * 4;
const start = parseStartRow(startS, H);

// Wrist axis from the opaque run just below the cuff, as palm-swap.mjs measures it.
let lo = W, hi = -1;
for (let y = start; y < Math.min(H, start + 12); y++) for (let x = 0; x < W; x++) if (data[at(x, y) + 3] > 128) { lo = Math.min(lo, x); hi = Math.max(hi, x); }
if (hi < lo) throw new Error(`No opaque forearm pixels found below startRow ${start}.`);
const axis = (lo + hi) / 2;

// Cheng's drawing: trim to its opaque hand, drop the painted cuff above the first skin row, recolour
// it to the target skin median. The cuff is pale cloth (r-g ~ 15); skin has r-g > 20.
const src = await sharp(sourceHand).ensureAlpha().raw().toBuffer({ resolveWithObject: true });
let { x0, y0, x1, y1 } = measureOpaqueBounds(src.data, src.info.width, src.info.height, 16);
for (let y = y0; y <= y1; y++) {
  let opaque = 0, skinPx = 0;
  for (let x = 0; x < src.info.width; x++) {
    const i = (y * src.info.width + x) * 4;
    if (src.data[i + 3] > 128) {
      opaque++;
      if (src.data[i] - src.data[i + 1] > 20 && src.data[i] - src.data[i + 2] > 25) skinPx++;
    }
  }
  if (opaque && skinPx / opaque >= 0.45) { y0 = y; break; }
}
// Discard the donor cuff's shadow and the small outline sticking out beyond it.
y0 += Math.round((y1 - y0) * 0.07);
const handW = x1 - x0 + 1, handH = y1 - y0 + 1;
validateHandBounds(handW, handH, "source hand");
const sw = src.info.width;
const hand = Buffer.alloc(handW * handH * 4);
for (let y = 0; y < handH; y++) for (let x = 0; x < handW; x++) {
  const si = ((y + y0) * sw + x + x0) * 4, di = (y * handW + x) * 4;
  hand[di] = src.data[si]; hand[di + 1] = src.data[si + 1]; hand[di + 2] = src.data[si + 2]; hand[di + 3] = src.data[si + 3];
}

// Target skin colour: median of warm skin pixels near the wrist (or the given r,g,b).
let skin = colorS ? colorS.split(",").map(Number) : null;
if (!skin) {
  const cols = [[], [], []];
  for (let y = Math.max(0, H - 320); y < H; y++) for (let x = 0; x < W; x++) {
    const i = at(x, y);
    if (data[i + 3] > 200 && data[i] > 160 && data[i] - data[i + 2] > 20) {
      cols[0].push(data[i]); cols[1].push(data[i + 1]); cols[2].push(data[i + 2]);
    }
  }
  skin = cols.map((a, ci) => a.length ? a.sort((p, q) => p - q)[a.length >> 1] : [236, 196, 180][ci]);
}
const chengSkin = [225, 190, 180];
const gain = skin.map((c, i) => c / chengSkin[i]);
for (let i = 0; i < hand.length; i += 4) {
  if (hand[i + 3] === 0) continue;
  hand[i] = Math.round(Math.min(255, hand[i] * gain[0]));
  hand[i + 1] = Math.round(Math.min(255, hand[i + 1] * gain[1]));
  hand[i + 2] = Math.round(Math.min(255, hand[i + 2] * gain[2]));
}

// Fit the drawing to the target hand's length below <startRow> and its painted hand width.
let hw = W, hx = 0, hy = 0;
for (let y = start; y < H; y++) for (let x = 0; x < W; x++) if (data[at(x, y) + 3] > 128) { hw = Math.min(hw, x); hx = Math.max(hx, x); hy = Math.max(hy, y); }
const baseHandWidth = Math.max(40, hx - hw + 1);
const targetW = Math.round(Math.min(handW * ((H - start) / handH), baseHandWidth * 1.06));
const targetH = H - start - 3;
validateHandBounds(targetW, targetH, "target hand");
const scaled = await sharp(hand, { raw: { width: handW, height: handH, channels: 4 } })
  .resize({ width: targetW, height: targetH, fit: "fill" })
  .raw().toBuffer({ resolveWithObject: true });
const out = Buffer.alloc(W * H * 4);
const ox = Math.round(axis - targetW / 2);
for (let y = 0; y < targetH; y++) for (let x = 0; x < targetW; x++) {
  const dx = ox + x, dy = start + y;
  if (dx < 0 || dx >= W || dy >= H) continue;
  const si = (y * targetW + x) * 4, di = at(dx, dy);
  out[di] = scaled.data[si]; out[di + 1] = scaled.data[si + 1]; out[di + 2] = scaled.data[si + 2]; out[di + 3] = scaled.data[si + 3];
}
await sharp(out, { raw: { width: W, height: H, channels: 4 } }).png().toFile(outFile);
console.log(`${outFile}: ${targetW}x${targetH} hand at wrist x=${axis.toFixed(1)}, y=${start}, skin ${skin}, gains ${gain.map((g) => g.toFixed(2))}`);
