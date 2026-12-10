// node add-clap.mjs <model.iki> [foreshorten=140]
// Adds ParamClapDepth (forearm foreshortening toward the elbow) and ensures both elbows reach 170°
// so foldClap() can bring the palms together at chest height without sweeping across each other.
// Rerunnable: replaces any previous ParamClapDepth parameter and warps.
import { readFileSync, writeFileSync } from "node:fs";

const [file, foreshortenS = "140"] = process.argv.slice(2);
if (!file) {
  console.error("Usage: node add-clap.mjs <model.iki> [foreshorten=140]");
  process.exit(1);
}
const foreshorten = +foreshortenS;
const model = JSON.parse(readFileSync(file, "utf8"));
const { width, height } = model.canvas;

const DEPTH_ID = "ParamClapDepth";
model.parameters = model.parameters.filter((p) => p.id !== DEPTH_ID);
model.parameters.push({ id: DEPTH_ID, name: "Clap forearm perspective", min: 0, max: 1, default: 0 });

for (const side of ["L", "R"]) {
  const elbowParam = model.parameters.find((p) => p.id === `ParamElbow${side}`);
  const elbowJoint = model.deformers.find((d) => d.id === `forearmDeformer_${side}`);
  if (elbowParam && elbowJoint && elbowParam.max < 170) {
    const binding = elbowJoint.bindings?.find((b) => b.parameter === `ParamElbow${side}` && b.channel === "rotate");
    if (binding && elbowParam.max > 0) {
      binding.to = (binding.to / elbowParam.max) * 170;
    }
    elbowParam.max = 170;
  }

  const part = model.parts.find((p) => p.id === `forearm_${side}`);
  if (!part || !elbowJoint) continue;
  part.warps = (part.warps ?? []).filter((w) => w.parameter !== DEPTH_ID);

  const elbowY = height / 2 - elbowJoint.pivot.y;
  let maxY = elbowY + 1;
  for (let i = 1; i < part.mesh.vertices.length; i += 2) {
    const cy = height / 2 - part.transform.y - part.mesh.vertices[i] * part.height;
    if (cy > maxY) maxY = cy;
  }
  const span = Math.max(1, maxY - elbowY);

  const offsets = part.mesh.vertices.map((vertex, i) => {
    if (i % 2 === 0) return 0;
    const canvasY = height / 2 - part.transform.y - vertex * part.height;
    const amount = Math.max(0, Math.min(1, (canvasY - elbowY) / span));
    return (foreshorten * amount) / part.height;
  });

  part.warps.push({
    parameter: DEPTH_ID,
    keyforms: [
      { value: 0, offsets: offsets.map(() => 0) },
      { value: 1, offsets },
    ],
  });
}

writeFileSync(file, JSON.stringify(model));
console.log(`Updated ${file} with ${DEPTH_ID} (foreshorten=${foreshorten})`);
