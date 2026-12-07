// SPDX-License-Identifier: AGPL-3.0-or-later
use serde::{Deserialize, Serialize};
use std::fs;
use std::path::PathBuf;

use crate::lily_file::atomic_write;

#[derive(Debug, Serialize, Deserialize, Default)]
pub struct AppSettings {
    /// Path to the directory containing template .docx files.
    pub templates_dir: Option<String>,
    /// Remembered window width from last session.
    #[serde(default)]
    pub window_width: Option<u32>,
    /// Remembered window height from last session.
    #[serde(default)]
    pub window_height: Option<u32>,
    /// UI theme: "light" or "dark".
    #[serde(default)]
    pub theme: Option<String>,
    /// UI zoom level as a percentage (100 = normal). Persisted across sessions.
    #[serde(default)]
    pub zoom: Option<u32>,
    /// Status bar size: "small", "medium", or "large".
    #[serde(default)]
    pub footer_size: Option<String>,
    /// Attorney whose approvals are recorded on drafts.
    #[serde(default)]
    pub attorney_name: Option<String>,
    /// Whether editors auto-save changes. Defaults to true when absent.
    #[serde(default)]
    pub autosave: Option<bool>,
    /// Directories containing client folders (like templates_dir but for clients).
    #[serde(default)]
    pub client_library_dirs: Vec<String>,
    /// Root whose client folders wait for Dropbox to report them up to date.
    #[serde(default)]
    pub dropbox_root: Option<String>,
    /// Command that starts the external drafting agent (default: opencode).
    #[serde(default)]
    pub agent_command: Option<String>,
    /// Optional model passed to the drafting agent.
    #[serde(default)]
    pub agent_model: Option<String>,
    /// Directory where the Lily repository and its CLI live, for the agent.
    #[serde(default)]
    pub agent_repo_dir: Option<String>,
    /// Ollama Cloud credential passed to the drafting CLI as OLLAMA_API_KEY.
    #[serde(default)]
    pub ollama_api_key: Option<String>,
}

fn settings_path() -> Result<PathBuf, String> {
    let config_dir =
        dirs::config_dir().ok_or_else(|| "Could not determine config directory".to_string())?;
    let app_dir = config_dir.join("lily");
    if !app_dir.exists() {
        fs::create_dir_all(&app_dir)
            .map_err(|e| format!("Failed to create config directory: {}", e))?;
    }
    Ok(app_dir.join("settings.json"))
}

#[tauri::command]
pub fn load_settings() -> Result<AppSettings, String> {
    let path = settings_path()?;
    if !path.exists() {
        return Ok(AppSettings::default());
    }
    let content =
        fs::read_to_string(&path).map_err(|e| format!("Failed to read settings: {}", e))?;
    serde_json::from_str(&content).map_err(|e| format!("Failed to parse settings: {}", e))
}

#[tauri::command]
pub fn save_settings(settings: AppSettings) -> Result<(), String> {
    let path = settings_path()?;
    let content = serde_json::to_string_pretty(&settings)
        .map_err(|e| format!("Failed to serialize settings: {}", e))?;
    atomic_write(&path, &content)?;
    Ok(())
}
