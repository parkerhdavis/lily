// SPDX-License-Identifier: AGPL-3.0-or-later
//! Turn an old questionnaire into the current Estate Planning Questionnaire.
//!
//! The CLI owns the conversion: it maps a fillable form deterministically,
//! transcribes a scanned, flat-text, or DOCX form page by page, and then
//! builds, validates, and reports. This module runs that CLI so the app and
//! the command line share behavior, including the answers file the attorney
//! edits before a rebuild.

use std::path::{Path, PathBuf};
use std::process::Command;

use serde::Serialize;
use serde_json::Value;
use tauri::command;

use crate::repository::repository;
use crate::sync::SyncPolicy;

const ANSWERS_FILE: &str = "Questionnaire Answers.json";

#[derive(Debug, Serialize)]
pub struct ConversionOutcome {
    /// `converted`, `needs_review`, or `failed`.
    pub status: String,
    pub questionnaire: Option<String>,
    pub kind: Option<String>,
    pub report: Option<String>,
    pub answers: Option<String>,
    pub page_count: u64,
    pub ok: bool,
    pub review: Vec<String>,
    pub mismatches: Vec<String>,
    pub message: String,
}

fn string_field(value: &Value, name: &str) -> Option<String> {
    value
        .get(name)
        .and_then(Value::as_str)
        .filter(|text| !text.is_empty())
        .map(str::to_string)
}

fn string_list(value: &Value, name: &str) -> Vec<String> {
    value
        .get(name)
        .and_then(Value::as_array)
        .map(|items| {
            items
                .iter()
                .filter_map(Value::as_str)
                .map(str::to_string)
                .collect()
        })
        .unwrap_or_default()
}

/// Read the CLI's structured result, including a `needs_review` or `failed`
/// outcome that exits non-zero.
fn parse_outcome(value: &Value) -> ConversionOutcome {
    ConversionOutcome {
        status: string_field(value, "status").unwrap_or_else(|| "failed".to_string()),
        questionnaire: string_field(value, "questionnaire"),
        kind: string_field(value, "kind"),
        report: string_field(value, "report"),
        answers: string_field(value, "answers"),
        page_count: value.get("page_count").and_then(Value::as_u64).unwrap_or(0),
        ok: value.get("ok").and_then(Value::as_bool).unwrap_or(false),
        review: string_list(value, "review"),
        mismatches: string_list(value, "mismatches"),
        message: string_field(value, "message").unwrap_or_default(),
    }
}

fn run_questionnaire_cli(
    action: &str,
    working_dir: &str,
    templates_dir: &str,
    agent_repo_dir: Option<String>,
    agent_model: Option<String>,
    api_key: Option<String>,
    sync: &SyncPolicy,
) -> Result<ConversionOutcome, String> {
    if let Some(message) = sync.blocking_message(Path::new(working_dir)) {
        return Err(message);
    }
    let repository = repository(agent_repo_dir)?;
    let mut command = Command::new(repository.join("scripts/lily"));
    command
        .arg("questionnaire")
        .arg(action)
        .arg("--client-dir")
        .arg(working_dir)
        .arg("--templates-dir")
        .arg(templates_dir);
    if let Some(model) = agent_model
        .as_deref()
        .filter(|value| !value.trim().is_empty())
    {
        command.arg("--agent-model").arg(model);
    }
    if let Some(key) = api_key.as_deref().filter(|value| !value.trim().is_empty()) {
        command.env("OLLAMA_API_KEY", key);
    }
    let output = command
        .output()
        .map_err(|error| format!("Failed to start the questionnaire workflow: {}", error))?;
    let stdout = String::from_utf8_lossy(&output.stdout);
    let stderr = String::from_utf8_lossy(&output.stderr);
    match serde_json::from_str::<Value>(stdout.trim()) {
        Ok(value) if value.is_object() => Ok(parse_outcome(&value)),
        _ => {
            let detail = stderr.trim();
            if detail.is_empty() {
                Err(format!(
                    "The questionnaire workflow printed no result: {}",
                    stdout.trim()
                ))
            } else {
                Err(format!("The questionnaire workflow failed: {}", detail))
            }
        }
    }
}

/// Convert this folder's old questionnaire into the current one.
#[command]
pub fn convert_client_questionnaire(
    working_dir: String,
    templates_dir: String,
    agent_model: Option<String>,
    agent_repo_dir: Option<String>,
    api_key: Option<String>,
) -> Result<ConversionOutcome, String> {
    run_questionnaire_cli(
        "convert",
        &working_dir,
        &templates_dir,
        agent_repo_dir,
        agent_model,
        api_key,
        &SyncPolicy::from_settings(),
    )
}

/// Rebuild the questionnaire from the attorney-edited root answers.
#[command]
pub fn rebuild_client_questionnaire(
    working_dir: String,
    templates_dir: String,
    agent_repo_dir: Option<String>,
) -> Result<ConversionOutcome, String> {
    run_questionnaire_cli(
        "rebuild",
        &working_dir,
        &templates_dir,
        agent_repo_dir,
        None,
        None,
        &SyncPolicy::from_settings(),
    )
}

/// Whether the folder already holds answers the attorney can rebuild from.
#[command]
pub fn questionnaire_has_answers(working_dir: String) -> bool {
    PathBuf::from(working_dir).join(ANSWERS_FILE).is_file()
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn a_cli_result_becomes_the_outcome_the_screen_uses() {
        let value: Value = serde_json::from_str(
            r#"{
                "status": "needs_review",
                "questionnaire": "/forms/old-questionnaire.pdf",
                "kind": "scanned",
                "report": "/client/Conversion Report.md",
                "answers": "/client/Questionnaire Answers.json",
                "page_count": 13,
                "ok": false,
                "review": ["a.client.dob: The birth date is illegible. (page 2)"],
                "mismatches": ["a.client.first_name: expected \"Alice\", read \"Alicia\""],
                "message": "The questionnaire was built with 13 page(s) but did not validate: 1 mismatch(es), 1 review item(s)."
            }"#,
        )
        .unwrap();
        let outcome = parse_outcome(&value);
        assert_eq!("needs_review", outcome.status);
        assert_eq!(Some("scanned".to_string()), outcome.kind);
        assert_eq!(
            Some("/client/Questionnaire Answers.json".to_string()),
            outcome.answers
        );
        assert_eq!(13, outcome.page_count);
        assert!(!outcome.ok);
        assert_eq!(1, outcome.review.len());
        assert_eq!(1, outcome.mismatches.len());
        assert!(outcome.message.contains("did not validate"));
    }

    #[test]
    fn missing_lists_and_fields_default_to_empty() {
        let value: Value =
            serde_json::from_str(r#"{"status":"failed","message":"No form"}"#).unwrap();
        let outcome = parse_outcome(&value);
        assert_eq!("failed", outcome.status);
        assert!(outcome.report.is_none());
        assert!(outcome.review.is_empty());
        assert!(outcome.mismatches.is_empty());
        assert_eq!(0, outcome.page_count);
    }

    #[cfg(unix)]
    #[test]
    fn a_dropbox_folder_that_is_not_up_to_date_never_runs_the_converter() {
        use std::fs;
        use std::os::unix::fs::PermissionsExt;

        let root = std::env::temp_dir().join(format!(
            "lily-questionnaire-sync-{}",
            uuid::Uuid::new_v4()
        ));
        let client = root.join("client");
        let repository = root.join("repo");
        fs::create_dir_all(&client).unwrap();
        fs::create_dir_all(repository.join("scripts")).unwrap();
        let marker = root.join("converter-ran");
        let cli_script = repository.join("scripts/lily");
        fs::write(
            &cli_script,
            format!(
                "#!/bin/sh\ntouch '{}'\nprintf '{{\"status\":\"converted\",\"ok\":true}}'\n",
                marker.display()
            ),
        )
        .unwrap();
        fs::set_permissions(&cli_script, fs::Permissions::from_mode(0o755)).unwrap();

        let policy = SyncPolicy::holding(&root, "syncing", &client);

        let error = run_questionnaire_cli(
            "convert",
            client.to_string_lossy().as_ref(),
            root.to_string_lossy().as_ref(),
            Some(repository.to_string_lossy().to_string()),
            None,
            None,
            &policy,
        )
        .unwrap_err();

        assert!(error.contains("Dropbox reports \"syncing\""), "{}", error);
        assert!(!marker.exists());
        let _ = fs::remove_dir_all(&root);
    }
}
