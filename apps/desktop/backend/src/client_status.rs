// SPDX-License-Identifier: AGPL-3.0-or-later
//! Report every client folder's readiness without changing any of them.
//!
//! The Python CLI owns the one readiness state machine: it walks the library,
//! reads each folder's questionnaire, engagement, and document plan, and
//! batches the Dropbox check. This module runs that command and hands its JSON
//! to the client list, so the desktop and the command line cannot drift.

use serde_json::Value;
use tauri::command;

use crate::docx_agent::repository;

/// Run `scripts/lily client status <library_root>` and return its report.
fn run_status_cli(library_root: &str, agent_repo_dir: Option<String>) -> Result<Value, String> {
    let repository = repository(agent_repo_dir)?;
    let output = std::process::Command::new(repository.join("scripts/lily"))
        .arg("client")
        .arg("status")
        .arg(library_root)
        .output()
        .map_err(|error| format!("Failed to start the client status command: {}", error))?;
    let stdout = String::from_utf8_lossy(&output.stdout);
    let stderr = String::from_utf8_lossy(&output.stderr);
    match serde_json::from_str::<Value>(stdout.trim()) {
        Ok(value) if value.is_object() => Ok(value),
        _ => {
            let detail = stderr.trim();
            if detail.is_empty() {
                Err(format!(
                    "The client status command printed no report: {}",
                    stdout.trim()
                ))
            } else {
                Err(format!("The client status command failed: {}", detail))
            }
        }
    }
}

/// Report every client folder under a library root without changing it.
#[command]
pub fn client_library_status(
    library_root: String,
    agent_repo_dir: Option<String>,
) -> Result<Value, String> {
    run_status_cli(&library_root, agent_repo_dir)
}

#[cfg(test)]
mod tests {
    use super::*;

    #[cfg(unix)]
    fn fake_cli(script: &str) -> (std::path::PathBuf, std::path::PathBuf) {
        use std::fs;
        use std::os::unix::fs::PermissionsExt;

        let root =
            std::env::temp_dir().join(format!("lily-client-status-{}", uuid::Uuid::new_v4()));
        let repository = root.join("repo");
        fs::create_dir_all(repository.join("scripts")).unwrap();
        let cli_script = repository.join("scripts/lily");
        fs::write(&cli_script, script).unwrap();
        fs::set_permissions(&cli_script, fs::Permissions::from_mode(0o755)).unwrap();
        (root, repository)
    }

    #[cfg(unix)]
    #[test]
    fn the_status_report_is_forwarded_with_the_library_root() {
        use std::fs;

        let root =
            std::env::temp_dir().join(format!("lily-client-status-args-{}", uuid::Uuid::new_v4()));
        fs::create_dir_all(&root).unwrap();
        let args_path = root.join("args.txt");
        let (workspace, repository) = fake_cli(&format!(
            "#!/bin/sh\nprintf '%s\\n' \"$@\" > '{}'\nprintf '%s' '{{\"root\":\"/library\",\"matters\":[]}}'\n",
            args_path.display()
        ));
        let value =
            run_status_cli("/library", Some(repository.to_string_lossy().to_string())).unwrap();
        assert_eq!("/library", value["root"]);
        let args = fs::read_to_string(&args_path).unwrap();
        assert_eq!("client\nstatus\n/library\n", args);
        let _ = fs::remove_dir_all(&workspace);
        let _ = fs::remove_dir_all(&root);
    }

    #[cfg(unix)]
    #[test]
    fn a_failed_command_reports_its_stderr() {
        let (workspace, repository) =
            fake_cli("#!/bin/sh\nprintf '{\"error\":\"Library root not found\"}' >&2\nexit 1\n");
        let error =
            run_status_cli("/missing", Some(repository.to_string_lossy().to_string())).unwrap_err();
        assert!(error.contains("Library root not found"), "{}", error);
        let _ = std::fs::remove_dir_all(&workspace);
    }

    #[test]
    fn a_missing_repository_is_named() {
        let root = std::env::temp_dir().join(format!(
            "lily-client-status-missing-{}",
            uuid::Uuid::new_v4()
        ));
        let error =
            run_status_cli("/library", Some(root.to_string_lossy().to_string())).unwrap_err();
        assert!(error.contains("was not found"), "{}", error);
    }
}
