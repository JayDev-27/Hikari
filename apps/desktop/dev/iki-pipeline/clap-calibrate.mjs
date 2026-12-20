// node clap-calibrate.mjs <src.iki> <out.iki> <clap-solve flags…>
// Finds the --dxL/--dyL/--dxR/--dyR corrections for clap-solve.mjs, so the drawn palms land exactly on the
// clap point. clap-solve aims the WRIST and models the hand as standing straight up from it; the flat hand
// drawing (clap-hand.mjs, bent by palm-swap.mjs) has its own palm centre, a little off that model. This solves
// src → out, asks iki's probe_rig where each `_palm` twin's palm centre lands at contact (ParamClapReach,
// ParamClapDepth and ParamClapPalm at 1), moves the aim by the miss and repeats until both palms are within
// 2 px. Prints the final flags; `out` is the solved model. Run from the folder holding the models (iki's MCP
// tools only read inside their working directory).
import { execFileSync } from "node:child_process";
import { copyFileSync, writeFileSync } from "node:fs";
import { basename, dirname, resolve } from "node:path";
import { fileURLToPath } from "node:url";

const here = dirname(fileURLToPath(import.meta.url));
const [src, out, ...solveFlags] = process.argv.slice(2);
if (!src || !out) throw new Error("usage: clap-calibrate.mjs <src.iki> <out.iki> <clap-solve flags…>");
const cwd = dirname(resolve(out));
const corr = { dxL: 0, dyL: 0, dxR: 0, dyR: 0 };
const pose = { ParamClapReach: 1, ParamClapDepth: 1, ParamClapPalm: 1 };
const flags = () => Object.entries(corr).map(([k, v]) => `--${k}=${v.toFixed(1)}`);
for (let it = 0; it < 6; it++) {
  copyFileSync(src, out);
  const text = execFileSync("node", [`${here}/clap-solve.mjs`, out, ...solveFlags, ...flags()], {
    env: { ...process.env, CLAP_DEBUG: "1" },
  }).toString();
  const sides = text.split("\n").filter((l) => l.startsWith("{")).map((l) => JSON.parse(l));
  const probe = resolve(cwd, ".clap-probe.json");
  writeFileSync(probe, JSON.stringify({
    modelPath: basename(out),
    queries: sides.map((d) => ({ op: "land", part: `forearm_${d.side}_palm`, points: [d.palmRest], pose })),
  }));
  const land = JSON.parse(execFileSync("node", [`${here}/call.mjs`, ".", "probe_rig", probe], { cwd }).toString());
  let worst = 0;
  sides.forEach((d, i) => {
    const [x, y] = land[i].points[0];
    const ex = x - d.P[0], ey = y - d.P[1];
    corr[`dx${d.side}`] -= ex;
    corr[`dy${d.side}`] -= ey;
    worst = Math.max(worst, Math.hypot(ex, ey));
    console.log(`pass ${it + 1} ${d.side}: palm lands (${x.toFixed(1)}, ${y.toFixed(1)}), aim (${d.P.join(", ")}), miss ${Math.hypot(ex, ey).toFixed(1)} px`);
  });
  if (worst < 2) break;
}
console.log(flags().join(" "));
