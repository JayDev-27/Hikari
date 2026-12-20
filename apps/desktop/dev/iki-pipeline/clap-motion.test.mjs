import { readFileSync } from "node:fs";
import { landParts } from "@ikijs/engine";
import { loadIkiModel } from "@ikijs/format";
import { PNG } from "pngjs";
import { describe, expect, it } from "vitest";
import { GESTURES, blendTimedArmPose } from "../../src/avatar/iki/gestures";

// Map both edges of each painted row to their mesh triangles once. The transparent
// margins of a hand's texture extend far beyond the fingers, so a quad bounding
// box can't tell us whether the hands cross.
function silhouette(model, part) {
  const { width, height, data } = PNG.sync.read(
    Buffer.from(model.textures[part.texture.index].source.split(",")[1], "base64"),
  );
  const { uvs, indices } = part.mesh;
  const edges = [];
  for (let y = Math.floor(uvs[1] * height); y < height; y++) {
    let left = width,
      right = -1;
    for (let x = 0; x < width; x++) {
      if (data[(y * width + x) * 4 + 3] < 128) continue;
      left = Math.min(left, x);
      right = x;
    }
    if (right < left) continue;
    for (const x of [left, right]) {
      const u = (x + 0.5) / width,
        v = (y + 0.5) / height;
      for (let i = 0; i < indices.length; i += 3) {
        const a = 2 * indices[i],
          b = 2 * indices[i + 1],
          c = 2 * indices[i + 2];
        const bx = uvs[b] - uvs[a],
          by = uvs[b + 1] - uvs[a + 1];
        const cx = uvs[c] - uvs[a],
          cy = uvs[c + 1] - uvs[a + 1];
        const det = bx * cy - by * cx;
        const s = ((u - uvs[a]) * cy - (v - uvs[a + 1]) * cx) / det;
        const t = ((v - uvs[a + 1]) * bx - (u - uvs[a]) * by) / det;
        if (s < 0 || t < 0 || s + t > 1) continue;
        edges.push({ a, b, c, s, t });
        break;
      }
    }
  }
  return (vertices, sign) => {
    let min = Infinity;
    for (const { a, b, c, s, t } of edges) {
      min = Math.min(min, sign * ((1 - s - t) * vertices[a] + s * vertices[b] + t * vertices[c]));
    }
    return min;
  };
}

describe.each(["Makima", "Reze", "Rize"])("%s clap", (name) => {
  const model = loadIkiModel(
    readFileSync(new URL(`../../../../characters/${name.toLowerCase()}/model/${name}.iki`, import.meta.url), "utf8"),
  );
  const ids = ["forearm_L_palm", "forearm_R_palm"];
  const edges = ids.map((id) =>
    silhouette(
      model,
      model.parts.find((p) => p.id === id),
    ),
  );
  const clap = GESTURES["clap-reach"].pose;
  function gap(pose) {
    const v = landParts(model, pose, ids);
    return edges[0](v.get(ids[0]), 1) + edges[1](v.get(ids[1]), -1);
  }

  it("keeps the hands apart during lift and return, even coming from a wave", () => {
    for (const from of [undefined, { ParamArmR: 1 }, GESTURES["wave-raised"].pose(0.45)]) {
      const gaps = [];
      for (let i = 0; i <= 200; i++) {
        for (const t of [i / 1000, 1 - i / 1000]) {
          const p = blendTimedArmPose(clap(t), from, t);
          if (p.ParamClapPalm > 0) gaps.push(gap(p));
        }
      }
      expect(Math.min(...gaps)).toBeGreaterThan(20);
    }
  });

  it("keeps the wrist mesh unfolded and the waving hand above its elbow", () => {
    const from = GESTURES["wave-raised"].pose(0.45);
    const triangles = ids.map((id) => model.parts.find((p) => p.id === id).mesh.indices);
    for (let i = 0; i <= 100; i++) {
      const t = i / 500;
      const pose = blendTimedArmPose(clap(t), from, t);
      expect([0, 1]).toContain(pose.ParamClapPalm);
      const landed = landParts(model, pose, ids);
      for (const [index, id] of ids.entries()) {
        const v = landed.get(id);
        const indices = triangles[index];
        for (let k = 0; k < indices.length; k += 3) {
          const a = 2 * indices[k],
            b = 2 * indices[k + 1],
            c = 2 * indices[k + 2];
          const area = (v[b] - v[a]) * (v[c + 1] - v[a + 1]) - (v[c] - v[a]) * (v[b + 1] - v[a + 1]);
          expect(area).toBeGreaterThan(0);
        }
      }
      // The first pair of vertices straddles the elbow, the last pair the fingertips.
      const v = landed.get(ids[1]);
      expect(v.at(-1) + v.at(-3)).toBeGreaterThan(v[1] + v[3]);
    }
  });

  it("touches on each beat and opens between beats", () => {
    for (const t of [0.35, 0.5, 0.65]) expect(Math.abs(gap(clap(t)))).toBeLessThan(5);
    for (const t of [0.275, 0.425, 0.575]) expect(gap(clap(t))).toBeGreaterThan(50);
  });
});
