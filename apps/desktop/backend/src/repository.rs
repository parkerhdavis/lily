// SPDX-License-Identifier: AGPL-3.0-or-later
//! Locate the Lily checkout whose CLI the app calls.

use std::path::PathBuf;

fn expand_home(value: &str) -> PathBuf {
    if let Some(rest) = value.strip_prefix("~/") {
        if let Some(home) = dirs::home_dir() {
            return home.join(rest);
        }
    }
    PathBuf::from(value)
}

pub(crate) fn repository(agent_repo_dir: Option<String>) -> Result<PathBuf, String> {
    let configured = agent_repo_dir
        .as_deref()
        .filter(|value| !value.trim().is_empty())
        .map(expand_home)
        .or_else(|| {
            dirs::home_dir()
                .map(|home| home.join("Software").join("lily"))
                .filter(|path| path.is_dir())
        });
    let repository = configured.ok_or_else(|| {
        "Set the Lily repository in Settings before drafting with the agent".to_string()
    })?;
    if !repository.join("scripts/lily").is_file() {
        return Err(format!(
            "The Lily agent CLI was not found under {}",
            repository.display()
        ));
    }
    Ok(repository)
}
