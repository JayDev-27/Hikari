//! Starts Hikari's core (Person B's Python process: STT → LLM → TTS on `ws://127.0.0.1:8765/ws`) and keeps it
//! running, so double-clicking Hikari is enough. DECISIONS 2026-11-26 (keys) and 2026-12-10 (supervisor).
//!
//! - **Someone else's core wins:** if the port already answers (a developer's `pnpm core`, the fake core), nothing is
//!   started; the supervisor checks again every few seconds and steps in if that core goes away.
//! - **Which core:** a bundled one (`Resources/hikari-core/bin/hikari-core`, for the python-build-standalone sidecar)
//!   or, until that ships, `uv run hikari-core` in the repo's `core/` folder (`HIKARI_CORE_DIR`, else found by walking
//!   up from the app binary, which works for `pnpm dev` and local bundles).
//! - **Keys and choices go in the environment at spawn:** each API key saved in the Keychain as
//!   `HIKARI_KEY_<PROVIDER>`, and the Conversation provider/model from Settings as `HIKARI_LLM_PROVIDER` /
//!   `HIKARI_LLM_MODEL`. The core's router falls back to local Ollama behind a cloud provider. Keys never cross the
//!   WebSocket, and the Python process never reads the Keychain itself.
//! - **Changes restart it:** when the LLM choice or the set of saved keys changes (`settings://changed`, or a key
//!   saved in Settings), the core is stopped and started again with the new environment (~15 s to reload models).
//! - **Crashes restart it** with backoff (2 s, 5 s, 15 s, 30 s, then every 60 s). Its output goes to
//!   `~/Library/Logs/com.hikari.companion/core.log`. It's stopped when the app quits.

use std::collections::BTreeMap;
use std::fs::OpenOptions;
use std::net::{SocketAddr, TcpStream};
use std::path::{Path, PathBuf};
use std::process::{Child, Command, Stdio};
use std::sync::atomic::{AtomicBool, Ordering};
use std::sync::{Arc, Mutex};
use std::time::Duration;

use serde_json::Value;
use tauri::{AppHandle, Listener, Manager, Runtime};

use crate::{secrets, settings_store};

pub const PORT: u16 = 8765;
const BACKOFF_S: [u64; 5] = [2, 5, 15, 30, 60];
/// Cloud providers whose Keychain keys the core may use (ids as in Settings and `secrets.rs`).
pub const KEY_PROVIDERS: [&str; 8] = [
    "groq",
    "cerebras",
    "openrouter",
    "openai",
    "gemini",
    "anthropic",
    "deepseek",
    "mistral",
];

#[derive(Default)]
pub struct CoreSupervisor {
    child: Mutex<Option<Child>>,
    /// The environment the running core was started with (to tell whether a settings change needs a restart).
    started_with: Mutex<Option<BTreeMap<String, String>>>,
    stopping: AtomicBool,
}

impl CoreSupervisor {
    /// Stop the core we started (app quitting, or a restart with new settings).
    pub fn stop_child(&self) {
        if let Some(mut c) = self.child.lock().unwrap().take() {
            log::info!("core: stopping (pid {})", c.id());
            let _ = Command::new("kill")
                .arg("-TERM")
                .arg(c.id().to_string())
                .status();
            for _ in 0..30 {
                if matches!(c.try_wait(), Ok(Some(_))) {
                    return;
                }
                std::thread::sleep(Duration::from_millis(100));
            }
            let _ = c.kill();
            let _ = c.wait();
        }
    }

    pub fn shutdown(&self) {
        self.stopping.store(true, Ordering::SeqCst);
        self.stop_child();
    }
}

/// How to run the core: the program, its arguments and the folder to run it in.
#[derive(Debug, PartialEq)]
pub struct Launch {
    pub program: PathBuf,
    pub args: Vec<String>,
    pub cwd: PathBuf,
}

fn port_open() -> bool {
    let addr = SocketAddr::from(([127, 0, 0, 1], PORT));
    TcpStream::connect_timeout(&addr, Duration::from_millis(300)).is_ok()
}

/// The repo's `core/` folder: `HIKARI_CORE_DIR`, else the nearest ancestor of `start` with `core/pyproject.toml`.
pub fn find_core_dir(env_dir: Option<&str>, start: &Path) -> Option<PathBuf> {
    if let Some(d) = env_dir.filter(|d| !d.is_empty()) {
        let p = PathBuf::from(d);
        return p.join("pyproject.toml").is_file().then_some(p);
    }
    start
        .ancestors()
        .map(|a| a.join("core"))
        .find(|c| c.join("pyproject.toml").is_file() && c.join("hikari_core").is_dir())
}

/// `uv` isn't on a GUI app's PATH: look where its installers put it.
pub fn find_uv(home: &Path, path_var: Option<&str>) -> Option<PathBuf> {
    let mut dirs: Vec<PathBuf> = path_var
        .unwrap_or_default()
        .split(':')
        .filter(|d| !d.is_empty())
        .map(PathBuf::from)
        .collect();
    dirs.extend([
        home.join(".local/bin"),
        home.join(".cargo/bin"),
        "/opt/homebrew/bin".into(),
        "/usr/local/bin".into(),
    ]);
    dirs.into_iter().map(|d| d.join("uv")).find(|p| p.is_file())
}

fn launch_for<R: Runtime>(app: &AppHandle<R>) -> Option<Launch> {
    if let Ok(res) = app.path().resource_dir() {
        let bundled = res.join("hikari-core/bin/hikari-core");
        if bundled.is_file() {
            return Some(Launch {
                program: bundled,
                args: vec![],
                cwd: res.join("hikari-core"),
            });
        }
    }
    let exe = std::env::current_exe().ok()?;
    let dir = find_core_dir(std::env::var("HIKARI_CORE_DIR").ok().as_deref(), &exe)?;
    let home = PathBuf::from(std::env::var("HOME").unwrap_or_default());
    let uv = find_uv(&home, std::env::var("PATH").ok().as_deref())?;
    Some(Launch {
        program: uv,
        args: vec!["run".into(), "--quiet".into(), "hikari-core".into()],
        cwd: dir,
    })
}

/// Settings provider ids → the core's preset names.
pub fn core_provider(app_provider: &str) -> &str {
    match app_provider {
        "local" | "" => "ollama",
        other => other,
    }
}

/// The environment the core gets: the LLM choice and every saved key (values are secrets: never log them).
pub fn core_env(
    settings: &Value,
    key: impl Fn(&str) -> Option<String>,
) -> BTreeMap<String, String> {
    let mut env = BTreeMap::new();
    let llm = &settings["providers"]["llm"];
    let provider = core_provider(llm["provider"].as_str().unwrap_or("local"));
    env.insert("HIKARI_LLM_PROVIDER".into(), provider.to_string());
    if let Some(model) = llm["model"]
        .as_str()
        .filter(|m| !m.is_empty() && *m != "auto")
    {
        env.insert("HIKARI_LLM_MODEL".into(), model.to_string());
    }
    for p in KEY_PROVIDERS {
        if let Some(k) = key(p).filter(|k| !k.is_empty()) {
            env.insert(format!("HIKARI_KEY_{}", p.to_ascii_uppercase()), k);
        }
    }
    env
}

fn current_env<R: Runtime>(app: &AppHandle<R>) -> BTreeMap<String, String> {
    let settings = settings_store::path(app)
        .map(|p| settings_store::load_from(&p))
        .unwrap_or(Value::Null);
    core_env(&settings, |p| secrets::read_key(p).ok().flatten())
}

fn spawn<R: Runtime>(app: &AppHandle<R>, sup: &CoreSupervisor) -> Result<(), String> {
    let launch = launch_for(app)
        .ok_or("no core found (set HIKARI_CORE_DIR, or install uv and keep the repo checkout)")?;
    let env = current_env(app);
    let log_path = app
        .path()
        .app_log_dir()
        .map_err(|e| e.to_string())?
        .join("core.log");
    if let Some(d) = log_path.parent() {
        let _ = std::fs::create_dir_all(d);
    }
    let out = OpenOptions::new()
        .create(true)
        .append(true)
        .open(&log_path)
        .map_err(|e| e.to_string())?;
    let err = out.try_clone().map_err(|e| e.to_string())?;
    let path = format!(
        "{}:/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin",
        std::env::var("PATH").unwrap_or_default()
    );
    let child = Command::new(&launch.program)
        .args(&launch.args)
        .current_dir(&launch.cwd)
        .envs(&env)
        .env("PATH", path)
        // The core exits by itself if this process dies without stopping it (kill -9, crash): parent_watch.py.
        .env("HIKARI_PARENT_PID", std::process::id().to_string())
        .stdin(Stdio::null())
        .stdout(out)
        .stderr(err)
        .spawn()
        .map_err(|e| format!("couldn't start {}: {e}", launch.program.display()))?;
    log::info!(
        "core: started pid {} ({} {} in {}), llm {}, {} key(s); log {}",
        child.id(),
        launch.program.display(),
        launch.args.join(" "),
        launch.cwd.display(),
        env.get("HIKARI_LLM_PROVIDER")
            .map(String::as_str)
            .unwrap_or("?"),
        env.keys().filter(|k| k.starts_with("HIKARI_KEY_")).count(),
        log_path.display()
    );
    *sup.child.lock().unwrap() = Some(child);
    *sup.started_with.lock().unwrap() = Some(env);
    Ok(())
}

/// Restart the core we started if its environment (LLM choice, saved keys) is out of date.
pub fn refresh<R: Runtime>(app: &AppHandle<R>) {
    let sup = app.state::<Arc<CoreSupervisor>>();
    let stale = {
        let started = sup.started_with.lock().unwrap();
        sup.child.lock().unwrap().is_some() && started.as_ref() != Some(&current_env(app))
    };
    if stale {
        log::info!("core: settings or keys changed, restarting it");
        sup.stop_child(); // the watch loop starts it again with the new environment
    }
}

pub fn setup<R: Runtime>(app: &AppHandle<R>) {
    let sup = Arc::new(CoreSupervisor::default());
    app.manage(sup.clone());
    if std::env::var("HIKARI_NO_CORE").is_ok_and(|v| v == "1") {
        log::info!("core: HIKARI_NO_CORE=1, not starting one");
        return;
    }
    let handle = app.clone();
    app.listen(settings_store::CHANGED, move |_| {
        let h = handle.clone();
        // Off the event thread: stopping waits for the process.
        std::thread::spawn(move || refresh(&h));
    });
    let handle = app.clone();
    std::thread::Builder::new()
        .name("core-supervisor".into())
        .spawn(move || watch(&handle, &sup))
        .expect("core supervisor thread");
}

fn watch<R: Runtime>(app: &AppHandle<R>, sup: &CoreSupervisor) {
    let mut failures = 0usize;
    let mut external_logged = false;
    while !sup.stopping.load(Ordering::SeqCst) {
        let exited = {
            let mut child = sup.child.lock().unwrap();
            match child.as_mut().map(Child::try_wait) {
                Some(Ok(Some(status))) => {
                    log::warn!("core: exited ({status})");
                    *child = None;
                    true
                }
                Some(Err(_)) => {
                    *child = None;
                    true
                }
                Some(Ok(None)) => {
                    failures = 0;
                    false
                }
                None => true,
            }
        };
        if exited && !sup.stopping.load(Ordering::SeqCst) {
            if port_open() {
                if !external_logged {
                    log::info!("core: one is already running on port {PORT}; using it");
                    external_logged = true;
                }
            } else {
                external_logged = false;
                match spawn(app, sup) {
                    Ok(()) => {}
                    Err(e) => log::warn!("core: {e}"),
                }
                // A core that dies at once, or can't start, waits longer each time.
                std::thread::sleep(Duration::from_secs(
                    BACKOFF_S[failures.min(BACKOFF_S.len() - 1)],
                ));
                failures += 1;
                continue;
            }
        }
        std::thread::sleep(Duration::from_secs(3));
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use serde_json::json;

    #[test]
    fn env_maps_settings_and_keys() {
        let s = json!({"providers": {"llm": {"provider": "groq", "model": "openai/gpt-oss-20b"}}});
        let env = core_env(&s, |p| (p == "groq").then(|| "gsk_secret".to_string()));
        assert_eq!(env["HIKARI_LLM_PROVIDER"], "groq");
        assert_eq!(env["HIKARI_LLM_MODEL"], "openai/gpt-oss-20b");
        assert_eq!(env["HIKARI_KEY_GROQ"], "gsk_secret");
        assert!(!env.contains_key("HIKARI_KEY_OPENAI"));
    }

    #[test]
    fn local_auto_means_the_cores_default() {
        let env = core_env(
            &json!({"providers": {"llm": {"provider": "local", "model": "auto"}}}),
            |_| None,
        );
        assert_eq!(env["HIKARI_LLM_PROVIDER"], "ollama");
        assert!(!env.contains_key("HIKARI_LLM_MODEL"));
        assert_eq!(
            core_env(&Value::Null, |_| None)["HIKARI_LLM_PROVIDER"],
            "ollama"
        ); // no settings yet
    }

    #[test]
    fn finds_the_core_folder_by_walking_up() {
        let root = std::env::temp_dir().join(format!("hikari-sup-{}", std::process::id()));
        let core = root.join("core");
        std::fs::create_dir_all(core.join("hikari_core")).unwrap();
        std::fs::write(core.join("pyproject.toml"), "").unwrap();
        let deep = root.join("apps/desktop/src-tauri/target/debug");
        std::fs::create_dir_all(&deep).unwrap();
        assert_eq!(
            find_core_dir(None, &deep.join("desktop")),
            Some(core.clone())
        );
        assert_eq!(
            find_core_dir(Some(core.to_str().unwrap()), Path::new("/")),
            Some(core.clone())
        );
        assert_eq!(find_core_dir(Some("/nonexistent"), &deep), None);
        std::fs::remove_dir_all(root).unwrap();
    }
}
