// Every installed Live2D pack must pass the Cubism standard audit with 0 errors
// (warnings are advisory). Skipped when Cubism Core or the packs are absent — both are
// git-ignored (licensed / large), so CI without them stays green.
import { existsSync, readFileSync, readdirSync, statSync } from "node:fs";
import { dirname, join } from "node:path";
import { fileURLToPath } from "node:url";
import { describe, expect, it } from "vitest";
import { GESTURES } from "../../src/avatar/iki/gestures";
import { auditIki, auditModel, auditPack } from "./audit.mjs";
import { coreAvailable } from "./core.mjs";

const root = join(dirname(fileURLToPath(import.meta.url)), "../../public/characters");
const packs = existsSync(root)
  ? readdirSync(root)
      .sort()
      .filter((id) => {
        const dir = join(root, id);
        if (!statSync(dir).isDirectory() || !existsSync(join(dir, "character.json"))) return false;
        const pj = JSON.parse(readFileSync(join(dir, "character.json"), "utf8"));
        return pj.modelPath?.endsWith(".model3.json") && existsSync(join(dir, pj.modelPath));
      })
  : [];

describe.skipIf(!coreAvailable() || packs.length === 0)("Live2D pack audit", () => {
  it.each(packs)("%s has no Cubism standard errors", async (id) => {
    const dir = join(root, id);
    const pj = JSON.parse(readFileSync(join(dir, "character.json"), "utf8"));
    const r = await auditModel(join(dir, pj.modelPath));
    for (const x of auditPack(dir, r)) if (x.level === "error") r.errors.push({ code: x.code, msg: x.msg });
    expect(r.errors.map((e) => `[${e.code}] ${e.msg}`)).toEqual([]);
  }, 30_000);
});


const source = join(dirname(fileURLToPath(import.meta.url)), "../../../../characters");
for (const id of readdirSync(source)) {
  const dir = join(source, id);
  if (!existsSync(join(dir, "character.json"))) continue;
  const pack = JSON.parse(readFileSync(join(dir, "character.json"), "utf8"));
  if (pack.renderer !== "iki" || !pack.modelPath) continue;
  const manifest = join(dir, "source/character.live2d.json");
  it.skipIf(!coreAvailable())(`${id} has a complete alternate Cubism rig`, async () => {
    const alternate = JSON.parse(readFileSync(manifest, "utf8"));
    expect(alternate.id).toBe(id);
    const report = await auditModel(join(dir, alternate.modelPath));
    const errors = auditPack(dir, report, alternate).filter(x => x.level === "error");
    expect([...report.errors, ...errors]).toEqual([]);
  }, 30_000);
  it(`${id} loads with valid face, motion and texture bindings`, () => {
    const report = auditIki(dir, pack);
    expect([...report.errors, ...report.warnings]).toEqual([]);
    for (const name of pack.signatureMotions ?? []) expect(GESTURES[name], name).toBeDefined();
  }, 30_000);
}
