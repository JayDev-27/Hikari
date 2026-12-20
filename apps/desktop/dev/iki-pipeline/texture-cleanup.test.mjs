import { describe, expect, it } from "vitest";
import { pruneUnreferencedTextures } from "./texture-cleanup.mjs";

function texture(name) {
  return { source: `data:image/png;base64,${name}` };
}

function modelWith(parts, textureNames) {
  return {
    textures: textureNames.map(texture),
    parts: parts.map(({ id, part, index }) => ({
      id,
      ...part,
      texture: { index, uv: { x: 0, y: 0, width: 1, height: 1 } },
    })),
  };
}

describe("texture cleanup for repeat rebuilds", () => {
  it("removes unreferenced textures and remaps part indices", () => {
    const model = modelWith(
      [
        { id: "body", index: 0 },
        { id: "forearm_L_palm", index: 2 },
        { id: "armpit_clap_R", index: 3 },
      ],
      ["body", "stale-old-palm", "palm", "armpit"]
    );

    const result = pruneUnreferencedTextures(model);

    expect(result).toMatchObject({ before: 4, after: 3, removed: 1, remappedParts: 2 });
    expect(model.textures.map((t) => t.source)).toEqual([
      "data:image/png;base64,body",
      "data:image/png;base64,palm",
      "data:image/png;base64,armpit",
    ]);
    expect(model.parts.map((p) => [p.id, p.texture.index])).toEqual([
      ["body", 0],
      ["forearm_L_palm", 1],
      ["armpit_clap_R", 2],
    ]);
  });

  it("keeps every texture used by a part, including shared textures", () => {
    const model = modelWith(
      [
        { id: "a", index: 1 },
        { id: "b", index: 1 },
        { id: "c", index: 3 },
      ],
      ["unused0", "shared", "unused2", "c"]
    );

    const result = pruneUnreferencedTextures(model);

    expect(result).toMatchObject({ before: 4, after: 2, removed: 2, remappedParts: 3 });
    expect(model.textures.map((t) => t.source)).toEqual([
      "data:image/png;base64,shared",
      "data:image/png;base64,c",
    ]);
    expect(model.parts.map((p) => p.texture.index)).toEqual([0, 0, 1]);
  });

  it("does not accumulate textures across two consecutive clap rebuilds", () => {
    const model = modelWith([{ id: "body", index: 0 }], ["body"]);
    const rebuild = (round) => {
      // Same operations as pose-clap.mjs, palm-swap.mjs and armpit-patch.mjs:
      // remove old generated parts, prune textures, then append replacements.
      model.parts = model.parts.filter((p) => !p.id.endsWith("_palm") && !p.id.startsWith("armpit_clap_"));
      pruneUnreferencedTextures(model);
      for (const side of ["L", "R"]) {
        const index = model.textures.length;
        model.textures.push(texture(`palm-${side}-${round}`));
        model.parts.push({ id: `forearm_${side}_palm`, texture: { index } });
        const armpitIndex = model.textures.length;
        model.textures.push(texture(`armpit-${side}-${round}`));
        model.parts.push({ id: `armpit_clap_${side}`, texture: { index: armpitIndex } });
      }
    };

    rebuild(1);
    expect(model.textures).toHaveLength(5);
    const firstRoundTextures = model.textures.map((t) => t.source);

    rebuild(2);
    expect(model.textures).toHaveLength(5);
    expect(model.textures.map((t) => t.source)).not.toEqual(firstRoundTextures);
    expect(model.textures.some((t) => t.source.includes("-1"))).toBe(false);
    expect(model.parts.every((p) => p.texture.index >= 0 && p.texture.index < model.textures.length)).toBe(true);
    const referenced = new Set(model.parts.map((p) => p.texture.index));
    expect(referenced.size).toBe(model.textures.length);
  });

  it("leaves models without textures or parts unchanged", () => {
    expect(pruneUnreferencedTextures(null)).toMatchObject({ removed: 0, after: 0 });
    const model = { textures: [], parts: [] };
    expect(pruneUnreferencedTextures(model)).toMatchObject({ removed: 0, after: 0 });
  });
});
