//! Her profile picture (DP): an image the user picks in Settings, copied into the app config dir as
//! `profile-photo-<ms>.<ext>` so it survives the original being moved. `settings.json` records which file is
//! current (`profilePhoto`, validated by `src/settings/model.ts`); with none, every window falls back to the active
//! pack's `avatar.webp`. The windows read the bytes through `profile_photo_read` and show them as a blob URL, so the
//! asset-protocol scope stays limited to character packs.
//!
//! "Use as WhatsApp DP" runs the messaging bridge (`core/`, PR #97) once:
//! `uv --directory <repo>/core run hikari-bridge --set-whatsapp-photo <image>`. That needs a source checkout (the
//! bridge isn't bundled), so it works in dev builds or with `HIKARI_CORE_DIR` set.

use std::path::{Path, PathBuf};
use std::process::Command;

use tauri::{AppHandle, Manager, Runtime};

const PREFIX: &str = "profile-photo-";
const EXTS: [&str; 4] = ["png", "jpg", "jpeg", "webp"];
const MAX_BYTES: u64 = 10 * 1024 * 1024;

fn dir<R: Runtime>(app: &AppHandle<R>) -> Result<PathBuf, String> {
    app.path().app_config_dir().map_err(|e| e.to_string())
}

fn ext_of(p: &Path) -> Option<String> {
    let e = p.extension()?.to_str()?.to_ascii_lowercase();
    EXTS.contains(&e.as_str()).then_some(e)
}

/// A file name this module wrote (`profile-photo-<digits>.<ext>`): never a path, so a crafted settings.json can't
/// make `profile_photo_read` open anything else.
pub fn valid_name(name: &str) -> bool {
    let Some(rest) = name.strip_prefix(PREFIX) else {
        return false;
    };
    let Some((stamp, ext)) = rest.split_once('.') else {
        return false;
    };
    !stamp.is_empty() && stamp.bytes().all(|b| b.is_ascii_digit()) && EXTS.contains(&ext)
}

/// Copy `src` into `dir` under a fresh name and remove older photos. Returns the new file name.
pub fn store_in(dir: &Path, src: &Path, stamp: u128) -> Result<String, String> {
    let ext = ext_of(src).ok_or("Pick a PNG, JPEG or WebP image.")?;
    let meta = std::fs::metadata(src).map_err(|e| format!("Couldn't read that file: {e}"))?;
    if !meta.is_file() {
        return Err("That isn't a file.".into());
    }
    if meta.len() > MAX_BYTES {
        return Err("That image is over 10 MB.".into());
    }
    std::fs::create_dir_all(dir).map_err(|e| e.to_string())?;
    let name = format!("{PREFIX}{stamp}.{ext}");
    let tmp = dir.join(format!("{name}.tmp"));
    std::fs::copy(src, &tmp).map_err(|e| e.to_string())?;
    std::fs::rename(&tmp, dir.join(&name)).map_err(|e| e.to_string())?;
    remove_all_but(dir, Some(&name));
    Ok(name)
}

fn remove_all_but(dir: &Path, keep: Option<&str>) {
    let Ok(entries) = std::fs::read_dir(dir) else {
        return;
    };
    for e in entries.flatten() {
        let n = e.file_name();
        let Some(n) = n.to_str() else { continue };
        if valid_name(n) && Some(n) != keep {
            let _ = std::fs::remove_file(e.path());
        }
    }
}

fn now_ms() -> u128 {
    std::time::SystemTime::now()
        .duration_since(std::time::UNIX_EPOCH)
        .map(|d| d.as_millis())
        .unwrap_or(0)
}

/// Copy the picked image in; the caller saves the returned name into settings.json.
#[tauri::command]
pub fn profile_photo_set<R: Runtime>(app: AppHandle<R>, path: String) -> Result<String, String> {
    store_in(&dir(&app)?, Path::new(&path), now_ms())
}

/// Back to the pack's portrait: delete every stored photo.
#[tauri::command]
pub fn profile_photo_clear<R: Runtime>(app: AppHandle<R>) -> Result<(), String> {
    remove_all_but(&dir(&app)?, None);
    Ok(())
}

#[tauri::command]
pub fn profile_photo_read<R: Runtime>(
    app: AppHandle<R>,
    name: String,
) -> Result<tauri::ipc::Response, String> {
    if !valid_name(&name) {
        return Err("not a profile photo".into());
    }
    let bytes = std::fs::read(dir(&app)?.join(&name)).map_err(|e| e.to_string())?;
    Ok(tauri::ipc::Response::new(bytes))
}

/// The repo's `core/` (the messaging bridge lives there): `HIKARI_CORE_DIR`, else the checkout this was built from.
fn core_dir() -> Option<PathBuf> {
    let candidates = [
        std::env::var_os("HIKARI_CORE_DIR").map(PathBuf::from),
        Some(Path::new(env!("CARGO_MANIFEST_DIR")).join("../../../core")),
    ];
    candidates
        .into_iter()
        .flatten()
        .find(|d| d.join("pyproject.toml").is_file())
        .and_then(|d| d.canonicalize().ok())
}

/// Apps opened from Finder get a bare PATH; uv and ffmpeg usually live in one of these.
fn tool_path() -> String {
    let home = std::env::var("HOME").unwrap_or_default();
    let mut dirs = vec![
        format!("{home}/.local/bin"),
        format!("{home}/.cargo/bin"),
        "/opt/homebrew/bin".to_string(),
        "/usr/local/bin".to_string(),
    ];
    if let Ok(p) = std::env::var("PATH") {
        dirs.push(p);
    }
    dirs.join(":")
}

fn find_uv(path: &str) -> Option<PathBuf> {
    path.split(':')
        .map(|d| Path::new(d).join("uv"))
        .find(|p| p.is_file())
}

/// The image to send: the stored photo if there is one, else the character pack's portrait from the checkout.
fn whatsapp_image(
    config: &Path,
    core: &Path,
    photo: Option<&str>,
    character: &str,
) -> Result<PathBuf, String> {
    if let Some(name) = photo {
        if !valid_name(name) {
            return Err("not a profile photo".into());
        }
        return Ok(config.join(name));
    }
    if character.is_empty()
        || !character
            .bytes()
            .all(|b| b.is_ascii_alphanumeric() || b == b'-' || b == b'_')
    {
        return Err("unknown character".into());
    }
    let p = core
        .join("..")
        .join("characters")
        .join(character)
        .join("avatar.webp");
    if p.is_file() {
        Ok(p)
    } else {
        Err(format!("{character} has no avatar.webp to send."))
    }
}

/// Set the WhatsApp business profile picture through the bridge. Runs off the main thread (it uploads).
#[tauri::command]
pub async fn whatsapp_set_photo<R: Runtime>(
    app: AppHandle<R>,
    photo: Option<String>,
    character: String,
) -> Result<(), String> {
    let core = core_dir().ok_or(
        "The messaging bridge isn't here: this needs Hikari's source checkout (or HIKARI_CORE_DIR).",
    )?;
    let image = whatsapp_image(&dir(&app)?, &core, photo.as_deref(), &character)?;
    let path = tool_path();
    let uv = find_uv(&path).ok_or("uv isn't installed (https://docs.astral.sh/uv/).")?;
    let out = tauri::async_runtime::spawn_blocking(move || {
        Command::new(uv)
            .arg("--directory")
            .arg(&core)
            .args(["run", "hikari-bridge", "--set-whatsapp-photo"])
            .arg(&image)
            .env("PATH", path)
            .output()
    })
    .await
    .map_err(|e| e.to_string())?
    .map_err(|e| format!("Couldn't run the bridge: {e}"))?;
    if out.status.success() {
        return Ok(());
    }
    let err = String::from_utf8_lossy(&out.stderr);
    // The bridge exits with "hikari-bridge: <reason>"; show that line rather than a traceback.
    let line = err
        .lines()
        .rev()
        .find(|l| l.contains("hikari-bridge:"))
        .or_else(|| err.lines().rev().find(|l| !l.trim().is_empty()))
        .unwrap_or("the bridge failed");
    log::warn!("whatsapp_set_photo: {err}");
    Err(line
        .trim()
        .trim_start_matches("hikari-bridge: ")
        .to_string())
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::fs;

    fn tmp(name: &str) -> PathBuf {
        let d = std::env::temp_dir().join(format!("hikari-photo-{name}-{}", now_ms()));
        let _ = fs::remove_dir_all(&d);
        fs::create_dir_all(&d).unwrap();
        d
    }

    #[test]
    fn names_are_ours_only() {
        assert!(valid_name("profile-photo-123.png"));
        assert!(valid_name("profile-photo-1.jpeg"));
        assert!(!valid_name("profile-photo-.png"));
        assert!(!valid_name("profile-photo-12.gif"));
        assert!(!valid_name("profile-photo-1/../x.png"));
        assert!(!valid_name("../profile-photo-1.png"));
        assert!(!valid_name("settings.json"));
    }

    #[test]
    fn stores_a_copy_and_drops_older_ones() {
        let d = tmp("store");
        let src = d.join("pic.PNG");
        fs::write(&src, b"png").unwrap();
        let cfg = d.join("cfg");
        let a = store_in(&cfg, &src, 1).unwrap();
        assert_eq!(a, "profile-photo-1.png");
        let b = store_in(&cfg, &src, 2).unwrap();
        assert!(!cfg.join(&a).exists());
        assert_eq!(fs::read(cfg.join(&b)).unwrap(), b"png");
        fs::write(cfg.join("settings.json"), b"{}").unwrap();
        remove_all_but(&cfg, None);
        assert!(!cfg.join(&b).exists());
        assert!(
            cfg.join("settings.json").exists(),
            "only photos are removed"
        );
        fs::remove_dir_all(d).unwrap();
    }

    #[test]
    fn rejects_other_files() {
        let d = tmp("reject");
        let src = d.join("notes.txt");
        fs::write(&src, b"x").unwrap();
        assert!(store_in(&d.join("cfg"), &src, 1).is_err());
        assert!(store_in(&d.join("cfg"), &d.join("missing.png"), 1).is_err());
        fs::remove_dir_all(d).unwrap();
    }

    #[test]
    fn whatsapp_image_prefers_the_photo_and_checks_ids() {
        let d = tmp("wa");
        let core = d.join("core");
        fs::create_dir_all(d.join("characters/reze")).unwrap();
        fs::create_dir_all(&core).unwrap();
        fs::write(d.join("characters/reze/avatar.webp"), b"w").unwrap();
        let cfg = d.join("cfg");
        assert_eq!(
            whatsapp_image(&cfg, &core, Some("profile-photo-5.png"), "reze").unwrap(),
            cfg.join("profile-photo-5.png")
        );
        assert!(whatsapp_image(&cfg, &core, Some("../x.png"), "reze").is_err());
        assert!(
            whatsapp_image(&cfg, &core, None, "reze")
                .unwrap()
                .ends_with("characters/reze/avatar.webp")
        );
        assert!(whatsapp_image(&cfg, &core, None, "../reze").is_err());
        assert!(whatsapp_image(&cfg, &core, None, "makima").is_err());
        fs::remove_dir_all(d).unwrap();
    }
}
