import { useEffect, useState } from "react";
import { invoke } from "@tauri-apps/api/core";
import { listen } from "@tauri-apps/api/event";
import { inTauri } from "../ui/coreBridge";
import { Subscriptions } from "../util/subscriptions";
import { normalizeSettings } from "./model";
import { loadSettings, preview } from "./native";

/**
 * Her profile picture (DP). The chosen image lives in the app config dir (src-tauri/src/profile_photo.rs) and
 * settings.json names it (`profilePhoto`); every window that shows her face reads that name, follows
 * `settings://changed`, and falls back to the active pack's avatar.webp when there's none.
 * Browser preview: a picked file is held in memory for this window only.
 */

const MIME: Record<string, string> = { png: "image/png", jpg: "image/jpeg", jpeg: "image/jpeg", webp: "image/webp" };
export const photoMime = (name: string) => MIME[name.split(".").pop()?.toLowerCase() ?? ""] ?? "application/octet-stream";

const sample = new Map<string, Blob>();

async function readPhoto(name: string): Promise<Blob> {
  if (inTauri()) {
    const bytes = await invoke<ArrayBuffer>("profile_photo_read", { name });
    return new Blob([bytes], { type: photoMime(name) });
  }
  const b = sample.get(name);
  if (!b) throw new Error("no such photo");
  return b;
}

/** Browser preview stand-in for the native file picker. */
function pickInBrowser(): Promise<File | null> {
  return new Promise((resolve) => {
    const input = document.createElement("input");
    input.type = "file";
    input.accept = "image/png,image/jpeg,image/webp";
    input.onchange = () => resolve(input.files?.[0] ?? null);
    input.oncancel = () => resolve(null);
    input.click();
  });
}

/** Ask for an image and copy it in. Resolves to the stored name, or null if the user cancelled. */
export async function pickProfilePhoto(): Promise<string | null> {
  if (inTauri()) {
    const { open } = await import("@tauri-apps/plugin-dialog");
    const path = await open({ multiple: false, directory: false, filters: [{ name: "Image", extensions: ["png", "jpg", "jpeg", "webp"] }] });
    if (typeof path !== "string") return null;
    return invoke<string>("profile_photo_set", { path });
  }
  if (!preview()) throw new Error("Only available in the Hikari app.");
  const file = await pickInBrowser();
  if (!file) return null;
  const ext = file.type === "image/jpeg" ? "jpg" : file.type === "image/webp" ? "webp" : "png";
  const name = `profile-photo-${Date.now()}.${ext}`;
  sample.clear();
  sample.set(name, file);
  return name;
}

export async function clearProfilePhoto(): Promise<void> {
  if (inTauri()) return invoke("profile_photo_clear");
  sample.clear();
}

/** Set the WhatsApp business profile picture via `hikari-bridge --set-whatsapp-photo` (needs the source checkout). */
export async function setWhatsAppPhoto(photo: string | null, character: string): Promise<void> {
  if (!inTauri()) throw new Error("Only available in the Hikari app.");
  return invoke("whatsapp_set_photo", { photo, character });
}

/** The stored photo's name from settings.json, kept current across windows (undefined while loading). */
export function useProfilePhotoName(): string | null | undefined {
  const [name, setName] = useState<string | null | undefined>(undefined);
  useEffect(() => {
    let live = true;
    loadSettings()
      .then((raw) => live && setName(normalizeSettings(raw).profilePhoto))
      .catch(() => live && setName(null));
    const subs = new Subscriptions();
    if (inTauri()) subs.add(listen<unknown>("settings://changed", (e) => setName(normalizeSettings(e.payload).profilePhoto)));
    return () => {
      live = false;
      subs.dispose();
    };
  }, []);
  return name;
}

/** A blob URL for a stored photo (revoked when the name changes or the component goes away). */
export function useProfilePhotoUrl(name: string | null | undefined): string | undefined {
  const [loaded, setLoaded] = useState<{ name: string; url: string } | null>(null);
  useEffect(() => {
    if (!name) return;
    let live = true;
    let url: string | undefined;
    readPhoto(name)
      .then((b) => {
        if (!live) return;
        url = URL.createObjectURL(b);
        setLoaded({ name, url });
      })
      .catch(() => {});
    return () => {
      live = false;
      if (url) URL.revokeObjectURL(url);
    };
  }, [name]);
  return name && loaded?.name === name ? loaded.url : undefined;
}

/** Her picture: the chosen DP if there is one, else the pack's portrait. */
export function useHerPhoto(packAvatar: string | undefined): string | undefined {
  const url = useProfilePhotoUrl(useProfilePhotoName());
  return url ?? packAvatar;
}
