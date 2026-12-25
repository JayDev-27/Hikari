import type { Visemes } from "../types";

/** The model's lip-sync parameters: its `LipSync` group, falling back to the standard mouth parameter. */
export function lipSyncIds(internal: unknown, known: Record<string, number>): string[] {
  const json = (internal as { settings?: { json?: { Groups?: Array<{ Target?: string; Name?: string; Ids?: string[] }> } } }).settings?.json;
  const declared = json?.Groups?.find((g) => g.Target === "Parameter" && g.Name === "LipSync")?.Ids?.filter((id) => id in known) ?? [];
  if (declared.length) return declared;
  return "ParamMouthOpenY" in known ? ["ParamMouthOpenY"] : [];
}

// Mao declares only ParamA for amplitude-based lip sync but actually has five vowel shapes.
const vowels = { ParamA: "aa", ParamI: "ih", ParamU: "ou", ParamE: "ee", ParamO: "oh" } as const;
export function vowelDriver(ids: string[], known: Record<string, number>) {
  const pairs = Object.entries(vowels);
  if (!ids.includes("ParamA") || !pairs.every(([id]) => id in known)) return;
  return (weights: Visemes, gain: number, write: (id: string, amount: number) => void) => {
    // Cross-fade without overdriving additive meshes or opening a closed consonant.
    const total = weights.aa + weights.ih + weights.ou + weights.ee + weights.oh;
    const scale = gain / Math.max(1, gain * total);
    for (const [id, key] of pairs) write(id, weights[key] * scale);
  };
}
