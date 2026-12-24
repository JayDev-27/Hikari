//! Only a desktop chat action can start a helper. No prompts on the command line or socket.
use crate::{core_supervisor, secrets, settings_store};
use serde_json::{Value, json};
use std::collections::BTreeMap;
use std::io::Write;
use std::process::{Command, Stdio};
use tauri::{Manager, Runtime, WebviewWindow};
use tauri_plugin_dialog::{DialogExt, MessageDialogButtons};

fn launch<R: Runtime>(
    window: &WebviewWindow<R>,
    flag: &str,
) -> Result<core_supervisor::Launch, String> {
    let mut cmd =
        core_supervisor::launch_for(window.app_handle()).ok_or("Hikari runtime unavailable")?;
    if !cmd.args.is_empty() {
        cmd.args.splice(
            0..0,
            ["--directory".into(), cmd.cwd.to_string_lossy().to_string()],
        );
    }
    cmd.args.push(flag.into());
    Ok(cmd)
}

#[tauri::command]
pub fn mcp_command<R: Runtime>(window: WebviewWindow<R>) -> Result<Value, String> {
    if window.label() != "settings" {
        return Err("Settings only".into());
    }
    let cmd = launch(&window, "--mcp")?;
    Ok(json!({"command":cmd.program, "args":cmd.args}))
}

fn destination(name: &str, settings: &Value) -> Result<String, String> {
    match name {
        "claude" => Ok("Claude Code".into()),
        "codex" => Ok("Codex".into()),
        "hermes" => Ok("Hermes Agent".into()),
        "opencode" => settings["openCodeModel"]
            .as_str()
            .filter(|s| s.starts_with("opencode/") && s.ends_with("-free"))
            .map(str::to_owned)
            .ok_or_else(|| "Choose a free model in Settings → Connections.".into()),
        "peekaboo" => Ok("Peekaboo on this Mac (may read or control the screen)".into()),
        "macos" => Ok("MacOS-MCP on this Mac (may read or control the screen)".into()),
        "mcp" => settings["mcpUrl"]
            .as_str()
            .filter(|s| secrets::valid_endpoint(s))
            .map(str::to_owned)
            .ok_or_else(|| "Add an MCP URL in Settings → Connections.".into()),
        _ => Err("Unknown connection".into()),
    }
}

#[tauri::command]
pub async fn ask_connection<R: Runtime>(
    window: WebviewWindow<R>,
    name: String,
    text: String,
) -> Result<String, String> {
    if window.label() != "chat" {
        return Err("Chat only".into());
    }
    if text.trim().is_empty() || text.chars().count() > 4000 {
        return Err("Send between 1 and 4000 characters.".into());
    }
    let mut settings = settings_store::load_from(&settings_store::path(window.app_handle())?);
    // First launch and settings saved before Connections existed have no model selection yet.
    if name == "opencode" && settings["openCodeModel"].is_null() {
        settings["openCodeModel"] = json!("opencode/deepseek-v4.1-flash-free");
    }
    let target = destination(&name, &settings)?;
    let cmd = launch(&window, "--connection")?;
    let input = json!({"name": name, "text": text, "model":settings["openCodeModel"], "url":settings["mcpUrl"]});
    tauri::async_runtime::spawn_blocking(move || {
        let allowed = window.dialog().message(format!(
            "Send to {target}?\n\nThis connection may use its own account, tools and permissions. Only this request will be sent.\n\n{text}"
        )).title("Hikari • External request")
          .buttons(MessageDialogButtons::OkCancelCustom("Send".into(), "Cancel".into())).blocking_show();
        if !allowed { return Err("Cancelled.".to_string()); }
        helper(cmd, input, BTreeMap::new())
    }).await.map_err(|e| e.to_string())?
}

fn helper(
    cmd: core_supervisor::Launch,
    input: Value,
    env: BTreeMap<String, String>,
) -> Result<String, String> {
    let mut child = Command::new(cmd.program)
        .env_remove("HIKARI_DISCOVERY_KEY")
        .envs(env)
        .args(cmd.args)
        .current_dir(cmd.cwd)
        .stdin(Stdio::piped())
        .stdout(Stdio::piped())
        .stderr(Stdio::piped())
        .spawn()
        .map_err(|e| format!("Couldn't start the connection helper: {e}"))?;
    let sent = child
        .stdin
        .take()
        .unwrap()
        .write_all(input.to_string().as_bytes());
    let result = child.wait_with_output().map_err(|e| e.to_string())?;
    sent.map_err(|e| e.to_string())?;
    if !result.status.success() {
        let stderr = String::from_utf8_lossy(&result.stderr);
        return Err(stderr
            .lines()
            .last()
            .unwrap_or("Connection failed.")
            .chars()
            .take(250)
            .collect());
    }
    Ok(String::from_utf8_lossy(&result.stdout).trim().to_owned())
}

/// Only the selected provider's key can enter the discovery helper. The webview receives model IDs.
#[tauri::command]
pub async fn connection_models<R: Runtime>(
    window: WebviewWindow<R>,
    provider: String,
    url: String,
) -> Result<Vec<String>, String> {
    if window.label() != "settings" {
        return Err("Settings only".into());
    }
    let cmd = launch(&window, "--connection")?;
    tauri::async_runtime::spawn_blocking(move || {
        let mut env = BTreeMap::new();
        let account = match provider.as_str() {
            "local" | "opencode" => None,
            "custom" if secrets::valid_endpoint(&url) => Some(format!("custom:{url}")),
            p if core_supervisor::KEY_PROVIDERS.contains(&p) => Some(p.to_owned()),
            _ => return Err("Unknown provider or invalid URL".into()),
        };
        if let Some(id) = account
            && let Some(key) = secrets::read_key(&id)?
        {
            env.insert("HIKARI_DISCOVERY_KEY".to_owned(), key);
        }
        let input = json!({"name":"models","provider":provider,"url":url});
        let output = helper(cmd, input, env)?;
        serde_json::from_str(&output).map_err(|_| "Expected a list of models".into())
    })
    .await
    .map_err(|e| e.to_string())?
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn fixed_targets_only() {
        let settings =
            json!({"openCodeModel":"opencode/a-free", "mcpUrl":"https://example.org/mcp"});
        assert_eq!(
            destination("opencode", &settings).unwrap(),
            "opencode/a-free"
        );
        assert_eq!(
            destination("mcp", &settings).unwrap(),
            "https://example.org/mcp"
        );
        assert!(destination("mcp", &json!({"mcpUrl":"http://remote/mcp"})).is_err());
        assert!(destination("sh", &settings).is_err());
    }
}
