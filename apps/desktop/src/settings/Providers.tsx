import { useEffect, useId, useRef, useState } from "react";
import { ModelDiscovery } from "./ModelDiscovery";
import { Badge, Card, IconKey, IconLock, Select, Sheet } from "./controls";
import {
  CAPABILITIES, PROVIDERS, endpoint, validModel, keyAccount, formatLatency, keysNeeded, maskedKey, modelName, modelsFor, providerName, statusBadge, summarize,
  validateApiKey, withModel, withProvider, type CapabilityDef, type HikariSettings, type StatusTable,
} from "./model";
import { deleteKey, keyStatus, setKey, type KeyPresence } from "./native";
import type { Toast } from "./Settings";

type Keys = Record<string, KeyPresence>;

export function Providers({ settings, onChange, statuses, connected, toast }: {
  settings: HikariSettings;
  onChange: (s: HikariSettings) => void;
  statuses: StatusTable;
  connected: boolean;
  toast: (kind: Toast["kind"], text: string) => void;
}) {
  const [keys, setKeys] = useState<Keys>({});
  const [editing, setEditing] = useState<string | null>(null);
  const needed = JSON.stringify(keysNeeded(settings).map(p => keyAccount(settings, p)));

  useEffect(() => {
    if (needed === "[]") return;
    let live = true;
    keyStatus(JSON.parse(needed))
      .then((list) => live && setKeys((k) => ({ ...k, ...Object.fromEntries(list.map((p) => [p.provider, p])) })))
      .catch((e) => live && toast("error", `Couldn't check the Keychain: ${String(e)}`));
    return () => {
      live = false;
    };
  }, [needed, toast]);

  return (
    <div className="se-stack">
      <Card footer={<><IconLock /> API keys are kept in your Mac's Keychain. Hikari never writes them to a file.</>}>
        {CAPABILITIES.map((def) => (
          <CapabilityRow key={def.id} def={def} settings={settings} onChange={onChange} statuses={statuses}
            connected={connected} keyInfo={keys[keyAccount(settings, settings.providers[def.id].provider)]} onEditKey={setEditing} />
        ))}
      </Card>
      <p className="se-hint">Provider changes restart the managed core. Voice Lab uses local Kokoro. Memory search uses a local Ollama embedding model when installed and falls back to text search.</p>
      {editing && (
        <KeySheet provider={editing} presence={keys[editing]} onDismiss={() => setEditing(null)}
          onSaved={(p, verb) => {
            setKeys((k) => ({ ...k, [p.provider]: p }));
            setEditing(null);
            toast("ok", `${providerName(p.provider.startsWith("custom:") ? "custom" : p.provider)} key ${verb}.`);
          }}
          onError={(e) => toast("error", e)} />
      )}
    </div>
  );
}

function CapabilityRow({ def, settings, onChange, statuses, connected, keyInfo, onEditKey }: {
  def: CapabilityDef;
  settings: HikariSettings;
  onChange: (s: HikariSettings) => void;
  statuses: StatusTable;
  connected: boolean;
  keyInfo?: KeyPresence;
  onEditKey: (provider: string) => void;
}) {
  const [draft, setDraft] = useState<HikariSettings | null>(null);
  const choice = settings.providers[def.id];
  const account = keyAccount(settings, choice.provider);
  const local = !!PROVIDERS[choice.provider]?.local;
  const { chosen, standIn } = summarize(statuses, def.id, choice.provider);
  const latency = chosen?.status === "active" || chosen?.status === "ok" ? formatLatency(chosen.latencyMs) : null;
  const providerOptions = def.providers.map((p) => ({ id: p.provider, name: providerName(p.provider) }));
  const models = choice.provider === "custom" ? [] : [...modelsFor(def.id, choice.provider)];
  if (!models.some(m => m.id === choice.model)) models.push({ id: choice.model, name: choice.model });
  if (def.id === "llm") models.push({ id: "@edit", name: "Enter model ID…" });
  const detail = [
    latency,
    chosen?.status === "benched" || chosen?.status === "error" ? chosen.reason : null,
    standIn ? `${PROVIDERS[standIn.provider]?.local ? "Local model" : providerName(standIn.provider)} is answering${standIn.model ? ` (${modelName(def.id, standIn.provider, standIn.model)})` : ""}` : null,
  ].filter(Boolean).join(" · ");

  return (
    <div className="se-prov">
      <div className="se-prov-title">
        <span className="se-prov-name">{def.title}</span>
        <span className="se-hint">{def.subtitle}</span>
      </div>
      <div className="se-prov-pickers">
        <Select label={`${def.title} provider`} value={choice.provider} options={providerOptions} disabled={providerOptions.length < 2}
          onChange={(p) => p === "custom" ? setDraft(withProvider(settings, def.id, p)) : onChange(withProvider(settings, def.id, p))} />
        <Select label={`${def.title} model`} value={choice.model} options={models} disabled={models.length < 2}
          onChange={(m) => m === "@edit" ? setDraft(settings) : onChange(withModel(settings, def.id, m))} />
      </div>
      {!local && (def.id === "stt" || def.id === "tts") && (
        <label className="se-speech-access se-hint">
          <input type="checkbox" checked={settings.speechAccess[def.id] === choice.provider}
            onChange={e => onChange({ ...settings, speechAccess: { ...settings.speechAccess, [def.id]: e.target.checked ? choice.provider : "" } })} />
          Send {def.id === "stt" ? "microphone audio" : "spoken reply text"} to {providerName(choice.provider)}. Leave off to use local speech.
        </label>
      )}
      <div className="se-prov-foot">
        <div className="se-prov-status">
          <Badge badge={statusBadge(chosen?.status, connected)} />
          {detail && <span className="se-hint se-ellipsis" title={detail}>{detail}</span>}
        </div>
        {def.id === "llm" && <button type="button" className="se-btn se-btn-small" onClick={() => setDraft(settings)}>
          {choice.provider === "custom" ? "Edit endpoint…" : "Model ID…"}
        </button>}
        <div className="se-prov-key">
          {local ? (
            <span className="se-hint">No key needed</span>
          ) : keyInfo?.saved ? (
            <button type="button" className="se-btn se-btn-small" onClick={() => onEditKey(account)} title="Change or remove this key">
              <IconKey /> <span className="se-mono">{maskedKey(keyInfo.last4)}</span>
            </button>
          ) : (
            <button type="button" className="se-btn se-btn-small se-btn-attn" onClick={() => onEditKey(account)}>
              <IconKey /> {choice.provider === "custom" ? "Optional key…" : "Add Key…"}
            </button>
          )}
        </div>
      </div>
      {choice.provider === "custom" && <span className="se-hint se-ellipsis" style={{ gridColumn: "1 / -1" }}>{settings.customUrl}</span>}
      {draft && <ModelSheet initial={draft} close={() => setDraft(null)} apply={onChange} />}
    </div>
  );
}

function ModelSheet({ initial, close, apply }: {
  initial: HikariSettings;
  close: () => void;
  apply: (settings: HikariSettings) => void;
}) {
  const { provider, model } = initial.providers.llm;
  const custom = provider === "custom";
  const [id, setId] = useState(model === "auto" ? "" : model);
  const [url, setUrl] = useState(initial.customUrl);
  const base = endpoint(url.trim());
  const ready = validModel(id.trim()) && (!custom || (base && !base.endsWith("/chat/completions")));
  const title = useId();
  return <Sheet onDismiss={close} labelledBy={title}>
    <h2 id={title}>{providerName(provider)}</h2>
    <p className="se-sheet-sub">{custom ? "Use an OpenAI-compatible base URL, including /v1 if required. Keys are saved separately for each URL." : "Enter the exact model ID from your provider."}</p>
    <form onSubmit={e => {
      e.preventDefault();
      if (ready) {
        apply(withModel({ ...initial, customUrl: custom ? base! : initial.customUrl }, "llm", id.trim()));
        close();
      }
    }}>
      {custom && <><input className="se-input se-mono" value={url} onChange={e => setUrl(e.target.value)}
        aria-label="API base URL" placeholder="https://example.com/v1" spellCheck={false} />
        <p className="se-field-msg">HTTPS or local HTTP only. Leave out keys, query strings and /chat/completions.</p></>}
      <input className="se-input se-mono" aria-label="Model ID" placeholder="Model ID" value={id}
        onChange={e => setId(e.target.value)} spellCheck={false} />
      {(!custom || (base && !base.endsWith("/chat/completions"))) &&
        <ModelDiscovery key={base} provider={provider} url={custom ? base! : ""} onChoose={setId} />}
      <p className="se-field-msg">{ready ? "The managed core restarts when the model changes." : "Enter a valid model ID and endpoint."}</p>
      <div className="se-sheet-actions"><span className="se-spacer" />
        <button type="button" className="se-btn" onClick={close}>Cancel</button>
        <button type="submit" className="se-btn se-btn-primary" disabled={!ready}>Apply</button>
      </div>
    </form>
  </Sheet>;
}

function KeySheet({ provider, presence, onDismiss, onSaved, onError }: {
  provider: string;
  presence?: KeyPresence;
  onDismiss: () => void;
  onSaved: (p: KeyPresence, verb: "saved" | "removed") => void;
  onError: (message: string) => void;
}) {
  const [value, setValue] = useState("");
  const [busy, setBusy] = useState(false);
  const input = useRef<HTMLInputElement>(null);
  const titleId = useId();
  const check = validateApiKey(provider, value);
  const name = provider.startsWith("custom:") ? "Custom API" : providerName(provider);
  useEffect(() => input.current?.focus(), []);

  const save = async () => {
    if (!check.ok || busy) return;
    setBusy(true);
    try {
      onSaved(await setKey(provider, check.value), "saved");
    } catch (e) {
      onError(String(e));
      setBusy(false);
    }
  };
  const remove = async () => {
    setBusy(true);
    try {
      await deleteKey(provider);
      onSaved({ provider, saved: false }, "removed");
    } catch (e) {
      onError(String(e));
      setBusy(false);
    }
  };

  return (
    <Sheet onDismiss={onDismiss} labelledBy={titleId}>
      <div className="se-sheet-icon"><IconKey /></div>
      <h2 id={titleId}>{name} API key</h2>
      <p className="se-sheet-sub">
        {presence?.saved ? <>Saved key <span className="se-mono">{maskedKey(presence.last4)}</span>. Paste a new one to replace it.</> : "Paste the key from your provider's console."}
      </p>
      <form onSubmit={(e) => { e.preventDefault(); void save(); }}>
        <input ref={input} className={`se-input se-mono${value && !check.ok ? " bad" : ""}`} type="password" value={value}
          onChange={(e) => setValue(e.target.value)} placeholder={PROVIDERS[provider]?.keyPrefixes?.[0] ? `${PROVIDERS[provider].keyPrefixes![0]}…` : "API key"}
          autoComplete="off" autoCorrect="off" autoCapitalize="off" spellCheck={false} aria-label={`${name} API key`}
          aria-invalid={!!value && !check.ok} aria-describedby={`${titleId}-msg`} />
        <p id={`${titleId}-msg`} className={`se-field-msg${check.error ? " error" : check.warning ? " warn" : ""}`}>
          {value ? (check.error ?? check.warning ?? "Looks right.") : "Stored in the Keychain on this Mac."}
        </p>
        <div className="se-sheet-actions">
          {presence?.saved && <button type="button" className="se-btn se-btn-danger-plain" disabled={busy} onClick={() => void remove()}>Remove Key</button>}
          <span className="se-spacer" />
          <button type="button" className="se-btn" onClick={onDismiss}>Cancel</button>
          <button type="submit" className="se-btn se-btn-primary" disabled={!check.ok || busy}>Save</button>
        </div>
      </form>
    </Sheet>
  );
}
