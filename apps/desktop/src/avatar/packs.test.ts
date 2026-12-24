import { loadIkiModel } from "@ikijs/format";
import { afterEach, describe, expect, it, vi } from "vitest";
import { builtinPacks, canChooseRig, saveRig, userUrl } from "./packs";
import { GESTURES as IKI_GESTURES } from "./iki/gestures";
import { personaSummary } from "../studio/Studio";
import { foldChat } from "../chat/Chat";

const SECTIONS = [
  "Identity",
  "Backstory",
  "Speech style",
  "Language style",
  "Addressing the user",
  "Likes and dislikes",
  "Emotional tendencies",
  "Gesture tendencies",
  "Boundaries",
  "Healthy companion",
];
const GESTURES = ["wave", "shrug", "facepalm", "laugh", "shy_look_away", "think_chin", "clap", "point", "pout", "cross_arms", "head_pat_react", "nod", "head_tilt", "bow"];

describe("built-in character packs", () => {
  const packs = builtinPacks(() => "iki");
  const cubism = builtinPacks(() => "live2d");

  it("can render every supplied persona in Cubism, keeping Iki as a per-character choice", () => {
    expect(cubism).toHaveLength(9);
    for (const p of cubism) {
      expect(p.renderer).toBe("live2d");
      expect(p.modelUrl).toMatch(/\.model3\.json$/);
      expect(p.personaText).toBe(packs.find(q => q.id === p.id)?.personaText);
      expect(canChooseRig(p)).toBe(p.importSlot === true);
      expect(canChooseRig({ ...p, source: "user" })).toBe(false);
    }
  });

  it("uses Cubism when installed, remembers Iki for one pack and falls back without the SDK", () => {
    const store = new Map<string, string>();
    vi.stubGlobal("window", { Live2DCubismCore: {} });
    vi.stubGlobal("localStorage", { getItem: store.get.bind(store), setItem: store.set.bind(store) });
    try {
      expect(builtinPacks().every(p => p.renderer === "live2d")).toBe(true);
      const reze = cubism.find(p => p.id === "reze")!;
      saveRig(reze, "iki");
      expect(builtinPacks().filter(p => p.renderer === "iki").map(p => p.id)).toEqual(["reze"]);
      saveRig(reze, "live2d");
      vi.stubGlobal("window", {});
      expect(builtinPacks().filter(p => p.renderer === "iki")).toHaveLength(5);
    } finally {
      vi.unstubAllGlobals();
    }
  });

  it("resolves all nine native characters (Live2D or Iki) and their replaceable slots", () => {
    expect(packs.map((p) => p.id).sort()).toEqual(["cheng-xiaoshi", "haru", "hiyori", "lu-guang", "makima", "mao", "reze", "rice", "rize"]);
    expect(packs.filter((p) => p.importSlot).map((p) => p.id).sort()).toEqual(["cheng-xiaoshi", "lu-guang", "makima", "reze", "rize"]);
    for (const p of packs) {
      expect(["live2d", "iki"]).toContain(p.renderer);
      expect(p.modelUrl).toMatch(p.renderer === "iki" ? /\.iki$/ : /\.model3\.json$/);
    }
  });

  interface Model {
    FileReferences: {
      Moc: string;
      Textures: string[];
      Physics: string;
      Motions: Record<string, { File: string }[]>;
      Expressions: { Name: string; File: string }[];
    };
  }
  const models = import.meta.glob<Model>("../../../../characters/*/model/*.model3.json", { eager: true, import: "default" });
  const files = import.meta.glob("../../../../characters/*/model/**/*", { query: "?url" });

  it.each(cubism.filter((p) => p.importSlot && p.renderer === "live2d"))("$displayName has matching motion, physics, texture and expression files", (p) => {
    const root = `../../../../characters/${p.id}/`;
    const refs = models[root + p.modelPath].FileReferences;
    const asset = (name: string) => expect(files).toHaveProperty([root + "model/" + name]);
    [refs.Moc, refs.Physics, ...refs.Textures, ...refs.Expressions.map((e) => e.File)].forEach(asset);
    for (const motions of Object.values(refs.Motions)) motions.forEach((m) => asset(m.File));
    for (const tag of ["idle", "tap_head", "tap_body", ...GESTURES, ...(p.signatureMotions ?? []), ...(p.speech?.motions ?? []), ...Object.values(p.speech?.emotionMotions ?? {}).flat()]) {
      const motion = p.motionMap![tag];
      expect(refs.Motions[motion.group][motion.index ?? 0], tag).toBeDefined();
    }
    for (const name of Object.values(p.expressionMap!)) expect(refs.Expressions.map((e) => e.Name)).toContain(name);
  });

  const ikiModels = import.meta.glob<string>("../../../../characters/*/model/*.iki", { eager: true, query: "?raw", import: "default" });
  it.each(packs.filter((p) => p.renderer === "iki"))("$displayName's Iki model is valid and declares what the pack maps", (p) => {
    const raw = ikiModels[`../../../../characters/${p.id}/${p.modelPath}`];
    expect(raw, "model file").toBeDefined();
    const model = loadIkiModel(raw);
    const expressions = (model.expressions ?? []).map((e) => e.id);
    for (const [emotion, id] of Object.entries(p.expressionMap ?? {})) expect(expressions, emotion).toContain(id);
    for (const [tag, m] of Object.entries(p.motionMap ?? {})) {
      const signature = p.signatureMotions?.includes(m.group) ? IKI_GESTURES[m.group] : undefined;
      expect(model.motions?.[m.group]?.[m.index ?? 0] ?? signature, tag).toBeDefined();
    }
    const parameters = new Set(model.parameters.map(({ id }) => id));
    for (const name of p.signatureMotions ?? []) {
      const gesture = IKI_GESTURES[name];
      expect(gesture, name).toBeDefined();
      for (const id of Object.keys(gesture.pose(0.5))) expect(parameters, name).toContain(id);
    }
  });

  it("every pack has a matching id, licence and a persona with all sections in order", () => {
    for (const p of packs) {
      expect(p.id).toMatch(/^[a-z0-9-]+$/);
      expect(p.license.source.length).toBeGreaterThan(5);
      expect(p.license.terms.length).toBeGreaterThan(10);
      const headings = [...p.personaText.matchAll(/^##\s+(.+)$/gm)].map((m) => m[1].trim());
      expect(headings, `${p.id} persona sections`).toEqual(SECTIONS);
      expect(personaSummary(p.personaText).length, `${p.id} identity`).toBeGreaterThan(60);
    }
  });

  it("personas mention only real protocol gesture tags and stay adult + honest", () => {
    for (const p of packs) {
      const gestureLine = p.personaText.split("## Gesture tendencies")[1].split("##")[0];
      const used = gestureLine.match(/\b[a-z]+(?:_[a-z]+)+\b|\b(wave|shrug|facepalm|laugh|clap|point|pout|nod|bow)\b/g) ?? [];
      for (const g of used) expect(GESTURES, `${p.id} uses unknown gesture "${g}"`).toContain(g);
      expect(p.personaText, `${p.id} adult`).toMatch(/adult/i);
      expect(p.personaText, `${p.id} AI honesty`).toMatch(/\bAI\b/);
    }
  });

  it("built-in Live2D motion maps point at groups that exist in the samples", () => {
    // Groups present in the official sample models (checked against CubismWebSamples).
    const groups: Record<string, string[]> = { hiyori: ["Idle", "TapBody"], haru: ["Idle", "TapBody"], mao: ["Idle", "TapBody"], rice: ["Idle", "TapBody"] };
    for (const p of packs.filter((x) => x.id in groups)) {
      for (const [tag, m] of Object.entries(p.motionMap ?? {})) expect(groups[p.id], `${p.id}.${tag}`).toContain(m.group);
    }
  });
});

describe("pack URLs", () => {
  it("serves imported packs from hikari-pack:// with real slashes (engine-relative paths work)", () => {
    expect(userUrl("reze", "model/My Model/reze.model3.json")).toBe("hikari-pack://localhost/reze/model/My%20Model/reze.model3.json");
  });
});

describe("personaSummary", () => {
  it("takes the first paragraph of the Identity section", () => {
    expect(personaSummary("# X\n\n## Identity\nShe is kind.\nVery kind.\n\nSecond para.\n\n## Backstory\nNo.")).toBe("She is kind. Very kind.");
  });
});

describe("foldChat", () => {
  it("streams her tokens into one line per turn and closes it on tts.end", () => {
    let lines = foldChat([], { kind: "user", text: "hi", via: "text" });
    lines = foldChat(lines, { kind: "her", text: "Na", turnId: "t1", append: true });
    lines = foldChat(lines, { kind: "her", text: "maste!", turnId: "t1", append: true });
    lines = foldChat(lines, { kind: "end", text: "", turnId: "t1" });
    lines = foldChat(lines, { kind: "her", text: "Again", turnId: "t1", append: true }); // after end → new line
    expect(lines.map((l) => [l.kind, l.text])).toEqual([
      ["user", "hi"],
      ["her", "Namaste!"],
      ["her", "Again"],
    ]);
  });
});

describe("listPacksStrict and listPacks", () => {
  afterEach(() => {
    vi.unstubAllGlobals();
    vi.doUnmock("@tauri-apps/api/core");
    vi.resetModules();
  });

  it("propagates userPacks() errors in listPacksStrict while tolerant listPacks falls back to built-ins", async () => {
    const err = new Error("list_user_packs failed");
    vi.resetModules();
    vi.stubGlobal("window", { __TAURI_INTERNALS__: {} });
    vi.doMock("@tauri-apps/api/core", () => ({
      invoke: vi.fn(async () => {
        throw err;
      }),
    }));

    const { builtinPacks: loadBuiltins, listPacks, listPacksStrict } = await import("./packs");
    await expect(listPacksStrict()).rejects.toThrow("list_user_packs failed");
    await expect(listPacks()).resolves.toEqual(loadBuiltins());
  });

  it("merges built-ins and user packs with overrides and existing sort order", async () => {
    vi.resetModules();
    vi.stubGlobal("window", { __TAURI_INTERNALS__: {} });
    vi.doMock("@tauri-apps/api/core", () => ({
      invoke: vi.fn(async (cmd: string) => {
        if (cmd === "list_user_packs") {
          return [
            {
              id: "reze",
              pack: {
                id: "reze",
                displayName: "Reze",
                renderer: "vrm",
                modelPath: "model/custom.vrm",
                importSlot: false,
                imported: true,
                license: { source: "User", terms: "MIT", url: "" },
              },
            },
            {
              id: "alpha-custom",
              pack: {
                id: "alpha-custom",
                displayName: "Alpha Custom",
                renderer: "vrm",
                modelPath: "model/alpha.vrm",
                imported: true,
                license: { source: "User", terms: "MIT", url: "" },
              },
            },
          ];
        }
        return [];
      }),
    }));

    const { listPacks, listPacksStrict } = await import("./packs");
    const strict = await listPacksStrict();
    const tolerant = await listPacks();
    expect(strict).toEqual(tolerant);
    expect(strict.find((p) => p.id === "reze")?.source).toBe("user");
    expect(strict.find((p) => p.id === "reze")?.modelUrl).toBe("hikari-pack://localhost/reze/model/custom.vrm");
    const firstImported = strict.findIndex((p) => p.imported);
    expect(firstImported).toBeGreaterThan(0);
    expect(strict.slice(firstImported).map((p) => p.id)).toEqual(["alpha-custom", "reze"]);
  });
});
