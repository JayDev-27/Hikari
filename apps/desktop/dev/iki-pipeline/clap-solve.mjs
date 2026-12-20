// node clap-solve.mjs <model.iki> --angle=35 --contactY=820 --sep=70 --startL=.. --startR=.. [--sides=L,R]
// Re-aims a palm-to-palm clap so the forearms angle UP from the elbows to the hands, as in a real clap seen
// from the front. Run after pose-clap.mjs and palm-swap.mjs (its --wristDeg should be 90 - angle, so the bent
// hand stands upright once the forearm is at `angle`).
//
// pose-clap.mjs solves the arm with the forearm at its full painted length. Seen from the front, a forearm
// that brings the hands to the chest points toward the viewer, so it looks shorter: at full length the only
// solution keeps the elbows high and the forearms level, and the bent hands sit on flat bars. This step fixes
// the forearm's direction instead (`angle` degrees above horizontal, toward the middle), finds how long the
// forearm must look for the upper arm to reach that elbow, and foreshortens the forearm to that length on
// ParamClapDepth. The forearm mesh is split at the wrist row so only the forearm shortens: the hand moves along
// whole instead of being squashed. The shoulder and elbow rotations on ParamClapReach are replaced to match.
// Both forearm parts (painted hand and `_palm` twin) get the same split and warp. Rerunnable.
import { readFileSync, writeFileSync } from "node:fs";
import { createRequire } from "node:module";
import { resolve as resolvePath } from "node:path";
import { pathToFileURL } from "node:url";

const req = createRequire(resolvePath(process.env.IKI_REPO ?? "../iki") + "/packages/mcp/package.json");
const sharp = (await import(pathToFileURL(req.resolve("sharp")).href)).default;

const flags = Object.fromEntries(
  process.argv.slice(2).filter((a) => a.startsWith("--")).map((a) => {
    const [k, ...v] = a.slice(2).split("=");
    return [k, v.join("=")];
  })
);
const file = process.argv.slice(2).find((a) => !a.startsWith("--"));
if (!file) throw new Error("usage: clap-solve.mjs <model.iki> --angle=35 --contactY=820 --sep=70 --startL=.. --startR=..");
const angle = (+(flags.angle ?? 35) * Math.PI) / 180;
const contactY = +(flags.contactY ?? 820);
const sep = +(flags.sep ?? 70);
const SIDES = (flags.sides ?? "L,R").split(",");

const model = JSON.parse(readFileSync(file, "utf8"));
const { width, height } = model.canvas;
const toCanvas = ({ x, y }) => [x + width / 2, height / 2 - y];
const sub = (a, b) => [a[0] - b[0], a[1] - b[1]];
const len = (v) => Math.hypot(v[0], v[1]);
const dir = ([x, y]) => Math.atan2(y, x);
const deg = (r) => ((((r * 180) / Math.PI + 540) % 360) + 360) % 360 - 180;

// The crop of a part's texture, as raw RGBA.
async function crop(part) {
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
  return { data, W: info.width, H: info.height };
}

// Split a quad mesh [TL, TR, BL, BR] at normalized height yW (between its top and bottom rows) into two quads,
// interpolating uvs and every warp keyform's offsets. Already-split meshes (6 vertices) are re-split from their
// outer rows so a rerun moves the wrist row instead of adding another.
function splitAt(part, yW) {
  const v = part.mesh.vertices, u = part.mesh.uvs;
  const n = v.length / 2;
  if (n !== 4 && n !== 6) throw new Error(`${part.id}: expected a quad (or an earlier split) mesh, got ${n} vertices`);
  const yT = v[1], yB = v[5];
  const f = (yT - yW) / (yT - yB);
  const lerp = (a, b) => a + (b - a) * f;
  part.mesh.vertices = [v[0], yT, v[2], yT, v[4], yB, v[6], yB, v[0], yW, v[2], yW];
  part.mesh.uvs = [u[0], u[1], u[2], u[3], u[4], u[5], u[6], u[7], lerp(u[0], u[4]), lerp(u[1], u[5]), lerp(u[2], u[6]), lerp(u[3], u[7])];
  part.mesh.indices = [4, 5, 0, 0, 5, 1, 2, 3, 4, 4, 3, 5];
  for (const w of part.warps ?? []) {
    for (const k of w.keyforms) {
      const o = k.offsets.slice(0, 8);
      k.offsets = [...o, lerp(o[0], o[4]), lerp(o[1], o[5]), lerp(o[2], o[6]), lerp(o[3], o[7])];
    }
  }
}

for (const side of SIDES) {
  const start = +flags[`start${side}`];
  if (!start) throw new Error(`clap-solve: pass --start${side}=<crop row where the hand begins>`);
  const fore = model.parts.find((p) => p.id === `forearm_${side}`);
  const twin = model.parts.find((p) => p.id === `forearm_${side}_palm`);
  if (!twin) throw new Error(`clap-solve: forearm_${side}_palm missing — run palm-swap.mjs first`);
  const shoulderJoint = model.deformers.find((d) => d.id === `armDeformer_${side}`);
  const elbowJoint = model.deformers.find((d) => d.id === `forearmDeformer_${side}`);
  const S = toCanvas(shoulderJoint.pivot);
  const E = toCanvas(elbowJoint.pivot);

  // The wrist: crop row `start`, on the arm's axis.
  const { data, W, H } = await crop(fore);
  const at = (x, y) => (y * W + x) * 4;
  let lo = W, hi = -1;
  for (let y = start; y < start + 12; y++) for (let x = 0; x < W; x++) if (data[at(x, y) + 3] > 128) { lo = Math.min(lo, x); hi = Math.max(hi, x); }
  const axis = (lo + hi) / 2;
  // The hand's length from the painted hanging hand (the twin's is bent, so its rows understate it).
  let last = start;
  for (let y = start; y < H; y++) for (let x = 0; x < W; x++) if (data[at(x, y) + 3] > 128) { last = y; break; }
  const yT = fore.mesh.vertices[1], yB = fore.mesh.vertices[5];
  const rowToY = (row) => yT + (row / H) * (yB - yT); // normalized vertex y of a crop row
  const W0 = [width / 2 + fore.transform.x - fore.width / 2 + (axis / W) * fore.width, height / 2 - fore.transform.y - rowToY(start) * fore.height];
  const F = sub(W0, E); // rest forearm, elbow → wrist
  const lf0 = len(F);
  // The bent hand's length (fingertips from the wrist), in canvas px; it stands straight up at contact.
  const hand = ((last - start) / H) * Math.abs(yT - yB) * fore.height;

  // Target: palms meet at the chest; palm centre halfway up the upright hand.
  const inward = E[0] < width / 2 ? 1 : -1;
  const P = [width / 2 - inward * (sep / 2), contactY];
  // --dxL/--dyL (canvas px): measured correction for where the drawn palm sits relative to the wrist model
  // below (probe_rig the palm point printed at the end, then move the aim by the miss).
  const Wt = [P[0] + +(flags[`dx${side}`] ?? 0), P[1] + hand / 2 + +(flags[`dy${side}`] ?? 0)];
  const d = [inward * Math.cos(angle), -Math.sin(angle)]; // forearm direction, elbow → wrist
  const u = len(sub(E, S));
  // Elbow Et = Wt - lf·d with |Et - S| = u: lf² - 2 lf (q·d) + |q|² - u² = 0, q = Wt - S.
  const q = sub(Wt, S);
  const qd = q[0] * d[0] + q[1] * d[1];
  const disc = qd * qd - (q[0] * q[0] + q[1] * q[1]) + u * u;
  if (disc < 0) throw new Error(`${side}: the upper arm cannot reach an elbow below the hands at ${flags.angle}° — lower the contact or the angle`);
  const roots = [qd + Math.sqrt(disc), qd - Math.sqrt(disc)].filter((r) => r > 0 && r <= lf0);
  if (!roots.length) throw new Error(`${side}: no foreshortened forearm fits (roots ${qd + Math.sqrt(disc)}, ${qd - Math.sqrt(disc)}; full ${lf0.toFixed(1)})`);
  const lf = Math.max(...roots);
  const Et = [Wt[0] - lf * d[0], Wt[1] - lf * d[1]];
  const shoulderTurn = dir(sub(E, S)) - dir(sub(Et, S));
  const elbowTurn = dir(F) - dir(d) - shoulderTurn;

  for (const joint of [shoulderJoint, elbowJoint]) joint.bindings = joint.bindings.filter((b) => b.parameter !== "ParamClapReach");
  shoulderJoint.bindings.push({ parameter: "ParamClapReach", channel: "rotate", from: 0, to: deg(shoulderTurn) });
  elbowJoint.bindings.push({ parameter: "ParamClapReach", channel: "rotate", from: 0, to: deg(elbowTurn) });

  // Foreshortening on ParamClapDepth: the wrist row and everything below it slide toward the elbow along the
  // rest forearm by (lf0 - lf); the elbow row stays. Only the forearm segment shortens, the hand moves whole.
  const yW = rowToY(start);
  const shrink = lf0 - lf;
  const fx = F[0] / lf0, fy = F[1] / lf0;
  for (const part of [fore, twin]) {
    part.warps = (part.warps ?? []).filter((w) => w.parameter !== "ParamClapDepth");
    splitAt(part, yW);
    const dx = (-shrink * fx) / part.width, dy = (shrink * fy) / part.height; // canvas y down → vertex y up
    const moved = [0, 0, 0, 0, dx, dy, dx, dy, dx, dy, dx, dy];
    part.warps.push({ parameter: "ParamClapDepth", keyforms: [{ value: 0, offsets: moved.map(() => 0) }, { value: 1, offsets: moved }] });
  }
  // The drawn palm's centre at rest (the twin's hand paint below the carried-over forearm rows), for probing.
  const tw = await crop(twin);
  let sx = 0, sy = 0, n = 0;
  const from = start + +(flags.overlap ?? 48);
  for (let y = from; y < tw.H; y++) for (let x = 0; x < tw.W; x++) if (tw.data[(y * tw.W + x) * 4 + 3] > 128) { sx += x; sy += y; n++; }
  const palmRest = [width / 2 + twin.transform.x - twin.width / 2 + (sx / n / tw.W) * twin.width, height / 2 - twin.transform.y - rowToY(sy / n) * twin.height];
  if (process.env.CLAP_DEBUG) console.log(JSON.stringify({ side, P, palmRest, E, W0, Et, Wt, lf, lf0 }));
  const above = (Math.atan2(-(Wt[1] - Et[1]), Math.abs(Wt[0] - Et[0])) * 180) / Math.PI;
  console.log(
    `${side}: elbow (${Et.map((v) => v.toFixed(0)).join(", ")}) forearm ${lf.toFixed(0)}/${lf0.toFixed(0)} px (${((100 * lf) / lf0).toFixed(0)}%),`,
    `${above.toFixed(1)}° up, hand ${hand.toFixed(0)} px, shoulder ${deg(shoulderTurn).toFixed(2)}°, elbow ${deg(elbowTurn).toFixed(2)}°`
  );
}
writeFileSync(file, JSON.stringify(model));
