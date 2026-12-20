// Prepare a two-joint rig for palm-swap.mjs and clap-solve.mjs.
import { readFileSync, writeFileSync } from "node:fs";
import { pruneUnreferencedTextures } from "./texture-cleanup.mjs";

const file = process.argv[2];
const model = JSON.parse(readFileSync(file, "utf8"));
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

writeFileSync(file, JSON.stringify(model));
