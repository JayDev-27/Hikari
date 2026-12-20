// Helpers for removing embedded textures that no part references any more.
// The build scripts rerun in place, so old palm twins and armpit patches are
// removed before replacements are added. Their embedded textures must be
// dropped too, or repeated rebuilds accumulate unused images in the model.

/**
 * Remove unreferenced model textures and remap part texture indices.
 * Referenced textures keep their relative order (by first reference in model.parts).
 */
export function pruneUnreferencedTextures(model) {
  if (!model || !Array.isArray(model.textures) || !Array.isArray(model.parts)) {
    return { before: 0, after: 0, removed: 0, remappedParts: 0 };
  }
  const textures = model.textures;
  const remap = new Map();
  for (const part of model.parts) {
    const index = part?.texture?.index;
    if (!Number.isInteger(index) || index < 0 || index >= textures.length) continue;
    if (!remap.has(index)) remap.set(index, remap.size);
  }
  const kept = [];
  for (const [oldIndex] of remap) kept.push(textures[oldIndex]);
  let remappedParts = 0;
  for (const part of model.parts) {
    const index = part?.texture?.index;
    if (!Number.isInteger(index) || !remap.has(index)) continue;
    const next = remap.get(index);
    if (next !== index) {
      part.texture.index = next;
      remappedParts++;
    }
  }
  const before = textures.length;
  model.textures = kept;
  return {
    before,
    after: kept.length,
    removed: before - kept.length,
    remappedParts,
  };
}
