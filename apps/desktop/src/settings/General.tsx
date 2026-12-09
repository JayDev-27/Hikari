import { useEffect, useMemo, useState, type CSSProperties } from "react";
import { ACTIVE_KEY, activeCharacterId } from "../avatar/characters";
import { builtinPacks } from "../avatar/packs";
import { characterHue, initials } from "../studio/format";
import { Card, Row, Segmented, Select, Switch } from "./controls";
import type { HikariSettings, LanguageSetting } from "./model";
import { getAutostart, setAutostart } from "./native";
import { clearProfilePhoto, pickProfilePhoto, setWhatsAppPhoto, useProfilePhotoUrl } from "./profilePhoto";
import type { Toast } from "./Settings";

/** The stage's own mic prefs (src/stage/runtime.ts reads them when it starts); every window shares this storage. */
const MIC_MODE = "hikari.micMode";
const MIC_DEVICE = "hikari.micDevice";
type MicMode = "ptt" | "open";

function readPref(key: string, fallback: string): string {
  try {
    return localStorage.getItem(key) ?? fallback;
  } catch {
    return fallback;
  }
}
function writePref(key: string, value: string): void {
  try {
    localStorage.setItem(key, value);
  } catch {
    /* storage unavailable: nothing to keep */
  }
}

const LANGUAGES: { id: LanguageSetting; name: string }[] = [
  { id: "auto", name: "Character's own" },
  { id: "hinglish", name: "Hinglish" },
  { id: "en", name: "English" },
  { id: "hi", name: "Hindi" },
];

function useInputDevices(): { id: string; name: string }[] {
  const [devices, setDevices] = useState<MediaDeviceInfo[]>([]);
  useEffect(() => {
    const md = navigator.mediaDevices;
    if (!md?.enumerateDevices) return;
    let live = true;
    const read = () => void md.enumerateDevices().then((all) => live && setDevices(all.filter((d) => d.kind === "audioinput" && d.deviceId && d.deviceId !== "default")));
    read();
    md.addEventListener?.("devicechange", read);
    return () => {
      live = false;
      md.removeEventListener?.("devicechange", read);
    };
  }, []);
  // Without mic permission in this window, WebKit hides device names: number them instead.
  return [{ id: "", name: "System default" }, ...devices.map((d, i) => ({ id: d.deviceId, name: d.label || `Microphone ${i + 1}` }))];
}

/** The character the stage shows (the Studio writes it to shared storage). */
function useActivePack() {
  const [id, setId] = useState(activeCharacterId());
  useEffect(() => {
    const sync = (e: StorageEvent) => e.key === ACTIVE_KEY && e.newValue && setId(e.newValue);
    window.addEventListener("storage", sync);
    return () => window.removeEventListener("storage", sync);
  }, []);
  const pack = useMemo(() => builtinPacks().find((p) => p.id === id), [id]);
  return { id, name: pack?.displayName ?? "Hikari", avatar: pack?.avatarUrl };
}

type Busy = null | "pick" | "whatsapp";

function ProfilePhoto({ settings, onChange, toast }: { settings: HikariSettings; onChange: (s: HikariSettings) => void; toast: (kind: Toast["kind"], text: string) => void }) {
  const who = useActivePack();
  const custom = useProfilePhotoUrl(settings.profilePhoto);
  const src = custom ?? who.avatar;
  const [busy, setBusy] = useState<Busy>(null);

  const run = async (kind: Exclude<Busy, null>, job: () => Promise<void>) => {
    setBusy(kind);
    try {
      await job();
    } catch (e) {
      toast("error", String(e));
    } finally {
      setBusy(null);
    }
  };
  const choose = () => run("pick", async () => {
    const name = await pickProfilePhoto();
    if (name) onChange({ ...settings, profilePhoto: name });
  });
  const reset = () => run("pick", async () => {
    await clearProfilePhoto();
    onChange({ ...settings, profilePhoto: null });
  });
  const whatsapp = () => run("whatsapp", async () => {
    await setWhatsAppPhoto(settings.profilePhoto, who.id);
    toast("ok", "WhatsApp profile picture updated.");
  });

  return (
    <Card title="Profile picture" footer="Shown in Chat and Memories. “Use as WhatsApp DP” runs the messaging bridge (hikari-bridge), so it needs WhatsApp set up in core/.env.">
      <div className="se-row se-photo-row">
        <span className={`se-photo${src ? " has-img" : ""}`} style={{ "--hue": characterHue(who.id) } as CSSProperties} aria-hidden="true">
          {src ? <img src={src} alt="" draggable={false} /> : initials(who.name)}
        </span>
        <div className="se-row-label">
          <span>{settings.profilePhoto ? "Your picture" : `${who.name}'s portrait`}</span>
          <span className="se-hint">{settings.profilePhoto ? "Shown instead of the active character's portrait." : "From the active character. Pick an image to use your own."}</span>
        </div>
        <div className="se-row-control">
          {settings.profilePhoto && <button type="button" className="se-btn se-btn-danger-plain" disabled={!!busy} onClick={() => void reset()}>Reset</button>}
          <button type="button" className="se-btn" disabled={!!busy} onClick={() => void choose()}>Choose…</button>
        </div>
      </div>
      <Row label="WhatsApp" hint="Set this picture as her WhatsApp business profile photo.">
        <button type="button" className="se-btn" disabled={!!busy} onClick={() => void whatsapp()}>{busy === "whatsapp" ? "Uploading…" : "Use as WhatsApp DP"}</button>
      </Row>
    </Card>
  );
}

export function General({ settings, onChange, toast }: { settings: HikariSettings; onChange: (s: HikariSettings) => void; toast: (kind: Toast["kind"], text: string) => void }) {
  const [login, setLogin] = useState<boolean | null>(null);
  const [loginBusy, setLoginBusy] = useState(false);
  const [mode, setMode] = useState<MicMode>(() => (readPref(MIC_MODE, "ptt") === "open" ? "open" : "ptt"));
  const [device, setDevice] = useState(() => readPref(MIC_DEVICE, ""));
  const devices = useInputDevices();
  const deviceOptions = devices.some((d) => d.id === device) ? devices : [...devices, { id: device, name: "Saved microphone (not connected)" }];

  useEffect(() => {
    let live = true;
    getAutostart().then((v) => live && setLogin(v)).catch(() => live && setLogin(null));
    return () => {
      live = false;
    };
  }, []);

  const toggleLogin = async (on: boolean) => {
    setLoginBusy(true);
    try {
      await setAutostart(on);
      setLogin(await getAutostart());
    } catch {
      setLogin(await getAutostart().catch(() => null));
    } finally {
      setLoginBusy(false);
    }
  };

  return (
    <div className="se-stack">
      <ProfilePhoto settings={settings} onChange={onChange} toast={toast} />

      <Card title="Startup">
        <Row label="Open Hikari at login" hint={login === null ? "Available in the Hikari app." : "She appears on your desktop when you log in."}>
          <Switch label="Open Hikari at login" checked={!!login} disabled={login === null || loginBusy} onChange={(v) => void toggleLogin(v)} />
        </Row>
      </Card>

      <Card title="Microphone" footer="Changes apply right away.">
        <Row label="Talk mode" hint={mode === "ptt" ? "Hold ⌥Space while you talk." : "She listens whenever the mic isn't muted (⌘⇧M)."}>
          <Segmented label="Talk mode" value={mode} onChange={(m) => { setMode(m); writePref(MIC_MODE, m); }}
            options={[{ id: "ptt", label: "Push to Talk" }, { id: "open", label: "Always Listening" }]} />
        </Row>
        <Row label="Input device" htmlFor="se-mic">
          <Select id="se-mic" label="Input device" value={device} options={deviceOptions} onChange={(d) => { setDevice(d); writePref(MIC_DEVICE, d); }} />
        </Row>
      </Card>

      <Card title="Language">
        <Row label="Default language" hint="“Character's own” follows each character's pack." htmlFor="se-lang">
          <Select id="se-lang" label="Default language" value={settings.language} options={LANGUAGES}
            onChange={(l) => onChange({ ...settings, language: l as LanguageSetting })} />
        </Row>
      </Card>
    </div>
  );
}
