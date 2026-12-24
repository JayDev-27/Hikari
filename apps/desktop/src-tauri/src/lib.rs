mod audit;
mod confirm;
mod connections;
mod core_supervisor;
mod dock;
mod hotkeys;
mod onboarding;
mod packs;
mod permissions;
mod presence;
mod profile_photo;
mod secrets;
mod settings_store;
mod stage;
mod sysmem;
mod tray;
mod windows;

use std::sync::Arc;

#[cfg_attr(mobile, tauri::mobile_entry_point)]
pub fn run() {
    tauri::Builder::default()
        .plugin(
            tauri_plugin_log::Builder::new()
                .level(if cfg!(debug_assertions) {
                    log::LevelFilter::Debug
                } else {
                    log::LevelFilter::Info
                })
                // Keep dependency chatter out of the debug log.
                .level_for("tao", log::LevelFilter::Info)
                .level_for("wry", log::LevelFilter::Info)
                .level_for("tauri", log::LevelFilter::Info)
                .build(),
        )
        .plugin(tauri_plugin_shell::init())
        .plugin(tauri_nspanel::init())
        .plugin(tauri_plugin_dialog::init())
        // Imported character packs: hikari-pack://localhost/<id>/<path> (real slashes, so
        // the Live2D engine's relative texture paths resolve; asset:// encodes them).
        .register_asynchronous_uri_scheme_protocol(packs::SCHEME, |ctx, req, responder| {
            let app = ctx.app_handle().clone();
            std::thread::spawn(move || responder.respond(packs::serve(&app, &req)));
        })
        .plugin(tauri_plugin_autostart::init(
            tauri_plugin_autostart::MacosLauncher::LaunchAgent,
            None,
        ))
        .manage(Arc::new(stage::StageState::default()))
        .manage(confirm::ConfirmRelayState::default())
        .invoke_handler(tauri::generate_handler![
            stage::set_click_through,
            confirm::submit_tool_confirmation,
            confirm::take_tool_confirmations,
            packs::list_user_packs,
            packs::import_model,
            packs::delete_user_pack,
            windows::show_window,
            audit::audit_append,
            audit::audit_read,
            audit::audit_reveal,
            audit::audit_clear,
            audit::audit_export,
            secrets::secret_set,
            secrets::secret_status,
            secrets::secret_delete,
            connections::mcp_command,
            connections::connection_models,
            connections::ask_connection,
            settings_store::settings_load,
            settings_store::settings_save,
            profile_photo::profile_photo_set,
            profile_photo::profile_photo_clear,
            profile_photo::profile_photo_read,
            profile_photo::whatsapp_set_photo,
            sysmem::memory_stats,
            onboarding::onboarding_open,
            onboarding::onboarding_finish,
            permissions::permissions_status,
            permissions::permission_request,
            permissions::permission_open_settings,
            permissions::relaunch_app,
        ])
        .on_window_event(windows::on_window_event)
        .setup(|app| {
            let handle = app.handle();
            // Accessory (menu bar only) unless the user ticked "Show in Dock".
            let show_in_dock = dock::init(handle);
            stage::setup(handle)?;
            tray::setup(handle, show_in_dock)?;
            hotkeys::setup(handle)?;
            // First run: the welcome window (until the user finishes it once).
            onboarding::setup(handle);
            presence::watch(handle);
            // Start her core (STT → LLM → TTS) unless one is already running; restart it if it dies.
            core_supervisor::setup(handle);
            // Debug builds: HIKARI_OPEN=studio,chat opens those panels at launch (testing without the tray).
            #[cfg(debug_assertions)]
            if let Ok(list) = std::env::var("HIKARI_OPEN") {
                for label in list.split(',').map(str::trim) {
                    if let Err(e) = windows::show(handle, label) {
                        log::warn!("HIKARI_OPEN {label}: {e}");
                    }
                }
            }
            Ok(())
        })
        .build(tauri::generate_context!())
        .expect("error while building Hikari")
        .run(|_app, _event| {
            // Quitting: stop the core we started (one we found running is left alone).
            if let tauri::RunEvent::Exit = _event
                && let Some(sup) = tauri::Manager::try_state::<
                    std::sync::Arc<core_supervisor::CoreSupervisor>,
                >(_app)
            {
                sup.shutdown();
            }
            // Dock icon clicked (or app relaunched from Finder): bring her back.
            #[cfg(target_os = "macos")]
            use tauri::Manager;
            #[cfg(target_os = "macos")]
            if let tauri::RunEvent::Reopen { .. } = _event
                && let Some(w) = _app.get_webview_window(stage::STAGE)
                && !w.is_visible().unwrap_or(true)
            {
                tray::set_stage_visible(_app, true);
            }
        });
}
