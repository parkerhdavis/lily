// SPDX-License-Identifier: AGPL-3.0-or-later
// Prevents additional console window on Windows in release
#![cfg_attr(not(debug_assertions), windows_subsystem = "windows")]

mod actions;
mod client_folders;
mod client_names;
mod client_status;
mod engagement;
mod finals;
mod lily_file;
mod pdf_questionnaire;
mod provenance;
mod questionnaire;
mod repository;
mod settings;
mod sync;
mod tidy;

use actions::{draft_client_documents, plan_client_documents};
use client_status::{client_library_status, client_lifecycle};
use engagement::detect_client_engagement;
use finals::{finalize_client_documents, plan_client_finals};
use lily_file::open_file_in_os;
use questionnaire::{
    convert_client_questionnaire, questionnaire_has_answers, rebuild_client_questionnaire,
};
use settings::{load_settings, save_settings};
use tauri::Manager;
use tidy::{apply_folder_tidy, plan_folder_tidy};
use tracing_subscriber::EnvFilter;

fn init_logging() {
    let log_dir = dirs::config_dir()
        .map(|d| d.join("lily").join("logs"))
        .expect("Could not determine config directory");
    std::fs::create_dir_all(&log_dir).ok();

    let file_appender = tracing_appender::rolling::daily(&log_dir, "lily.log");

    tracing_subscriber::fmt()
        .with_env_filter(
            EnvFilter::try_from_default_env().unwrap_or_else(|_| EnvFilter::new("lily=info")),
        )
        .with_writer(file_appender)
        .with_ansi(false)
        .init();

    tracing::info!("Lily starting up");
}

fn main() {
    init_logging();
    tauri::Builder::default()
        .plugin(tauri_plugin_dialog::init())
        .plugin(tauri_plugin_fs::init())
        .setup(|app| {
            // Restore saved window size from settings, if available. The window
            // is created hidden (`visible: false`), so this resize happens
            // off-screen and is never seen as an intermediate frame.
            if let Ok(settings) = settings::load_settings() {
                if let (Some(w), Some(h)) = (settings.window_width, settings.window_height) {
                    if let Some(window) = app.get_webview_window("main") {
                        let size = tauri::LogicalSize::new(w as f64, h as f64);
                        let _ = window.set_size(size);
                    }
                }
            }

            // Safety net for the hidden-until-painted window. The frontend calls
            // `show_main_window` once the splash has painted; if it never does
            // (bundle failed to load/parse, render threw before mount, etc.) we'd
            // otherwise strand an invisible-but-running window. Reveal it
            // unconditionally after a grace period. `show()` is idempotent, so
            // racing the frontend's call is harmless.
            let safety_handle = app.handle().clone();
            std::thread::spawn(move || {
                std::thread::sleep(std::time::Duration::from_secs(5));
                if let Some(window) = safety_handle.get_webview_window("main") {
                    if !window.is_visible().unwrap_or(true) {
                        tracing::warn!(
                            "frontend never called show_main_window; revealing via safety net"
                        );
                        let _ = window.show();
                        let _ = window.set_focus();
                    }
                }
            });

            Ok(())
        })
        .on_window_event(|window, event| {
            if let tauri::WindowEvent::CloseRequested { .. } = event {
                // Save current window size to settings before closing.
                if let Ok(size) = window.inner_size() {
                    if let Ok(scale) = window.scale_factor() {
                        let logical_w = (size.width as f64 / scale).round() as u32;
                        let logical_h = (size.height as f64 / scale).round() as u32;
                        if let Ok(mut current) = settings::load_settings() {
                            current.window_width = Some(logical_w);
                            current.window_height = Some(logical_h);
                            let _ = settings::save_settings(current);
                        }
                    }
                }
            }
        })
        .invoke_handler(tauri::generate_handler![
            show_main_window,
            load_settings,
            save_settings,
            plan_client_documents,
            draft_client_documents,
            plan_client_finals,
            finalize_client_documents,
            detect_client_engagement,
            plan_folder_tidy,
            apply_folder_tidy,
            convert_client_questionnaire,
            rebuild_client_questionnaire,
            questionnaire_has_answers,
            open_file_in_os,
            client_lifecycle,
            client_library_status,
        ])
        .run(tauri::generate_context!())
        .expect("error while running tauri application");
}

/// Reveal the main window. It is created hidden (`visible: false` in
/// tauri.conf.json) so the OS never shows the unpainted webview, the static
/// `index.html` fallback, or the live `set_size` resize in `.setup()`. The
/// frontend calls this once the splash has actually painted, so the window's
/// first on-screen frame is the splash itself. A setup-side safety timer
/// (see `main`) reveals the window anyway if the frontend never calls.
#[tauri::command]
fn show_main_window(app: tauri::AppHandle) {
    if let Some(window) = app.get_webview_window("main") {
        let _ = window.show();
        let _ = window.set_focus();
    }
}
