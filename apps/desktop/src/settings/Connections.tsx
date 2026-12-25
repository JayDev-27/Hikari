import { useEffect, useState } from "react";
import { invoke } from "@tauri-apps/api/core";
import { ModelDiscovery } from "./ModelDiscovery";
import { Card, Row, Select } from "./controls";
import { endpoint, freeModel, type HikariSettings } from "./model";
import { preview } from "./native";

type Command = { command: string; args: string[] };
const quote = (s: string) => "'" + s.replaceAll("'", "'\\''") + "'";

export function Connections({ settings, onChange }: {
  settings: HikariSettings;
  onChange: (value: HikariSettings) => void;
}) {
  const [url, setUrl] = useState(settings.mcpUrl);
  const [model, setModel] = useState(settings.openCodeModel);
  const [host, setHost] = useState("codex");
  const [cmd, setCmd] = useState<Command | undefined>(() => preview() ? { command: "uv", args: ["--directory", "/path/to/Hikari/core", "run", "hikari-mcp"] } : undefined);
  const [error, setError] = useState("");
  const [copied, setCopied] = useState("");
  const base = url.trim() ? endpoint(url.trim()) : "";
  const valid = freeModel(model.trim()) && base !== null;
  const changed = settings.mcpUrl !== base || settings.openCodeModel !== model.trim();

  useEffect(() => {
    if (!preview()) void invoke<Command>("mcp_command").then(setCmd).catch(e => setError(String(e)));
  }, []);
  const launch = cmd ? [cmd.command, ...cmd.args].map(quote).join(" ") : "";
  const snippet = !cmd ? "" : host === "json" ? JSON.stringify({ mcpServers: { hikari: cmd } }, null, 2)
    : host === "hermes" ? "mcp_servers:\n  hikari:\n    command: " + JSON.stringify(cmd.command) + "\n    args: " + JSON.stringify(cmd.args)
    : host + " mcp add hikari -- " + launch;

  return <div className="se-stack">
    <Card title="Ask from Chat" footer="Install and sign in to each CLI first. Hikari asks before sending a single message. The agent can use its own tools and account.">
      <Row label="Claude Code" hint="Built-in tools disabled"><code>/claude</code></Row>
      <Row label="Codex" hint="Read-only sandbox"><code>/codex</code></Row>
      <Row label="Hermes Agent" hint="One-shot query"><code>/hermes</code></Row>
      <Row label="OpenCode" hint="Plan mode with a free model"><code>/opencode</code></Row>
    </Card>
    <Card title="Mac controls" footer="Install the local server first. Each action requires approval and may need macOS permissions. Tool results stay in Chat.">
      <Row label="Peekaboo" hint="See available desktop tools"><code>/peekaboo list</code></Row>
      <Row label="MacOS-MCP" hint="Inspect or interact with apps"><code>/macos list</code></Row>
    </Card>
    <Card title="Connection settings" footer="Use /mcp list to see tools, then /mcp tool_name followed by a JSON object. Only unauthenticated Streamable HTTP servers are supported.">
      <form className="se-connections" onSubmit={e => {
        e.preventDefault();
        if (!valid) return;
        onChange({ ...settings, mcpUrl: base, openCodeModel: model.trim() });
        setUrl(base);
      }}>
        <label htmlFor="oc-model">OpenCode model ID</label>
        <input className="se-input se-mono" id="oc-model" value={model} onChange={e => setModel(e.target.value)} spellCheck={false} />
        <ModelDiscovery provider="opencode" onChoose={setModel} />
        <span className="se-hint">Choose a free model from the installed CLI or enter an opencode/ ID ending in -free.</span>
        <label htmlFor="mcp-url">MCP server URL</label>
        <input className="se-input se-mono" id="mcp-url" placeholder="http://127.0.0.1:8000/mcp" value={url}
          onChange={e => setUrl(e.target.value)} autoComplete="off" spellCheck={false} />
        <span className="se-hint">Use HTTPS or local HTTP. Leave blank to disconnect. Keep secrets out of URLs.</span>
        <button type="submit" className="se-btn se-btn-primary" disabled={!valid || !changed}>{changed ? "Save connections" : "Saved"}</button>
      </form>
    </Card>
    <Card title="Use Hikari as an MCP server" footer="Connect trusted clients only. Requests to ask_hikari share your active conversation, memory and voice output. Keep Hikari running.">
      <Row label="Client" hint={host === "hermes" ? "Merge into ~/.hermes/config.yaml" : host === "json" ? "Merge into your MCP configuration" : "Run in Terminal"}>
        <Select label="MCP client" value={host} onChange={setHost} options={[
          { id: "codex", name: "Codex" }, { id: "claude", name: "Claude Code" },
          { id: "hermes", name: "Hermes Agent" }, { id: "json", name: "Other (JSON)" },
        ]} />
      </Row>
      <div className="se-connections">
        <pre className="se-mono">{error || snippet}</pre>
        <button className="se-btn" disabled={!snippet} onClick={async () => {
          try { await navigator.clipboard.writeText(snippet); setCopied(snippet); }
          catch { setCopied("manual"); }
        }}>{copied === "manual" ? "Select the text to copy" : copied && copied === snippet ? "Copied" : "Copy"}</button>
      </div>
    </Card>
  </div>;
}
