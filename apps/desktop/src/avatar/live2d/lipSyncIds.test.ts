import { describe, expect, it } from "vitest";
import { lipSyncIds, vowelDriver } from "./lipSyncIds";

const internal = (Groups: unknown) => ({ settings: { json: { Groups } } });
const known = { ParamMouthOpenY: 8, ParamA: 3, ParamEyeLOpen: 1 };

describe("lipSyncIds", () => {
  it("uses the model's LipSync group (the official Mao drives ParamA, not ParamMouthOpenY)", () => {
    expect(lipSyncIds(internal([{ Target: "Parameter", Name: "LipSync", Ids: ["ParamA"] }]), known)).toEqual(["ParamA"]);
  });

  it("supports several lip-sync parameters and ignores ones the moc doesn't have", () => {
    expect(lipSyncIds(internal([{ Target: "Parameter", Name: "LipSync", Ids: ["ParamA", "ParamGhost", "ParamMouthOpenY"] }]), known)).toEqual(["ParamA", "ParamMouthOpenY"]);
  });

  it("falls back to ParamMouthOpenY when the model declares no group", () => {
    expect(lipSyncIds(internal([]), known)).toEqual(["ParamMouthOpenY"]);
    expect(lipSyncIds({}, known)).toEqual(["ParamMouthOpenY"]);
  });

  it("returns nothing when there is no mouth parameter at all", () => {
    expect(lipSyncIds(internal([]), { ParamEyeLOpen: 1 })).toEqual([]);
  });
});

it("blends Mao's five vowel meshes and closes them all on silence", () => {
  const drive = vowelDriver(["ParamA"], { ...known, ParamI: 2, ParamU: 4, ParamE: 5, ParamO: 6 });
  const values: Record<string, number> = {};
  const write = (id: string, v: number) => { values[id] = v; };
  drive!({ aa: 0, ih: 0.6, ou: 0.4, ee: 0, oh: 0 }, 2, write);
  expect(values).toEqual({ ParamA: 0, ParamI: 0.6, ParamU: 0.4, ParamE: 0, ParamO: 0 });
  drive!({ aa: 0, ih: 0, ou: 0, ee: 0, oh: 0 }, 1, write);
  expect(Object.values(values)).toEqual([0, 0, 0, 0, 0]);
  expect(vowelDriver(["ParamA"], known)).toBeUndefined();
});
