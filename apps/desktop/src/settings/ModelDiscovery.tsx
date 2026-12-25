import { useState } from "react";
import { invoke } from "@tauri-apps/api/core";
import { Select } from "./controls";
import { preview } from "./native";
import { modelsFor, validModel } from "./model";

/** Mount with the URL as key so that an old request cannot populate another endpoint. */
export function ModelDiscovery({ provider, url = "", onChoose }: {
  provider: string;
  url?: string;
  onChoose: (id: string) => void;
}) {
  const [ids, setIds] = useState<string[]>([]);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const list = async () => {
    setError("");
    setBusy(true);
    try {
      const result = preview()
        ? provider === "opencode" ? ["opencode/example-free"] : modelsFor("llm", provider).map(m => m.id)
        : await invoke<string[]>("connection_models", { provider, url });
      const valid = result.filter(validModel);
      if (!valid.length) throw new Error("No models found. Enter the ID manually.");
      setIds(valid);
    } catch (e) {
      setError(String(e));
    } finally {
      setBusy(false);
    }
  };
  const free = provider === "opencode";
  return <div className="se-discovery">
    {ids.length ? <Select label="Available models" value="" onChange={onChoose}
      options={[{ id: "", name: ids.length === 1 ? "Choose a model…" : `Choose from ${ids.length} models…` }, ...ids.map(id => ({ id, name: id }))]} />
      : <button type="button" className="se-btn se-btn-small" disabled={busy} onClick={() => void list()}>
        {busy ? "Checking…" : free ? "Find free models" : "List available models"}
      </button>}
    {error && <span className="se-hint" role="alert">{error}</span>}
  </div>;
}
