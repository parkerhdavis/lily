// SPDX-License-Identifier: AGPL-3.0-or-later
//! Read the engagement stage's durable record and decide whether drafting may start.
//!
//! `1 - Engagement/Engagement.json` is the record an engagement reading writes
//! and the attorney may edit. This module only reads it: a pure readiness
//! decision over the record, the detection command that runs the reading
//! script, and the gate text the drafting action shows when the record is not
//! ready.

use std::fs;
use std::path::{Path, PathBuf};
use std::process::Command;

use serde::{Deserialize, Serialize};
use tauri::command;

use crate::client_folders::{ENGAGEMENT_DIR, ENGAGEMENT_RECORD};
use crate::repository::repository;
use crate::sync::SyncPolicy;

/// The reading script's default budget for one model turn.
const ENGAGEMENT_TIMEOUT: &str = "1800";

#[derive(Debug, Clone, Default, Serialize, Deserialize)]
pub struct EngagementSource {
    /// Path relative to `1 - Engagement`.
    #[serde(default)]
    pub file: String,
    /// The page image the evidence is visible on, when the source is paginated.
    #[serde(default)]
    pub page: Option<u32>,
    /// The words that carry the evidence.
    #[serde(default)]
    pub quote: String,
    /// `signature`, `payment`, `schedule`, or `other`.
    #[serde(default)]
    pub kind: String,
}

#[derive(Debug, Clone, Default, Serialize, Deserialize)]
pub struct EngagementSources {
    #[serde(default)]
    pub signed_engagement: Vec<EngagementSource>,
    #[serde(default)]
    pub payment_received: Vec<EngagementSource>,
    #[serde(default)]
    pub signing_date: Vec<EngagementSource>,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct EngagementReviewItem {
    #[serde(default)]
    pub field: Option<String>,
    #[serde(default)]
    pub note: String,
    #[serde(default)]
    pub source: Option<String>,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct EngagementSourceFile {
    /// Path relative to `1 - Engagement`.
    pub path: String,
    pub sha256: String,
}

/// The durable engagement record. Every field is defaulted so an
/// attorney-edited file remains readable.
#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct EngagementRecord {
    #[serde(default = "schema_version")]
    pub schema_version: u32,
    #[serde(default)]
    pub signed_engagement: bool,
    #[serde(default)]
    pub payment_received: bool,
    #[serde(default)]
    pub signing_date: String,
    #[serde(default)]
    pub sources: EngagementSources,
    #[serde(default)]
    pub review: Vec<EngagementReviewItem>,
    #[serde(default)]
    pub source_files: Vec<EngagementSourceFile>,
}

fn schema_version() -> u32 {
    1
}

impl Default for EngagementRecord {
    fn default() -> Self {
        Self {
            schema_version: 1,
            signed_engagement: false,
            payment_received: false,
            signing_date: String::new(),
            sources: EngagementSources::default(),
            review: Vec::new(),
            source_files: Vec::new(),
        }
    }
}

/// Whether a string is a real calendar date written as `YYYY-MM-DD`.
pub fn is_iso_date(value: &str) -> bool {
    if value.len() != 10 {
        return false;
    }
    let bytes = value.as_bytes();
    if bytes[4] != b'-' || bytes[7] != b'-' {
        return false;
    }
    if bytes
        .iter()
        .enumerate()
        .any(|(index, byte)| index != 4 && index != 7 && !byte.is_ascii_digit())
    {
        return false;
    }
    chrono::NaiveDate::parse_from_str(value, "%Y-%m-%d").is_ok()
}

/// The readiness decision over a record, with one readable reason per gap.
#[derive(Debug, Clone, Serialize)]
pub struct EngagementReadiness {
    pub ready: bool,
    pub reasons: Vec<String>,
    pub signing_date: Option<String>,
}

/// Decide readiness from the record alone; this never calls the model.
pub fn readiness(record: Option<&EngagementRecord>) -> EngagementReadiness {
    let Some(record) = record else {
        return EngagementReadiness {
            ready: false,
            reasons: vec![
                "The engagement files have not been read; no Engagement.json is in the engagement folder"
                    .to_string(),
            ],
            signing_date: None,
        };
    };
    let mut reasons = Vec::new();
    if !record.signed_engagement {
        reasons.push("The signed engagement letter is not recorded".to_string());
    }
    if !record.payment_received {
        reasons.push("Payment is not recorded".to_string());
    }
    let signing_date = is_iso_date(&record.signing_date).then(|| record.signing_date.clone());
    if signing_date.is_none() {
        reasons.push("The signing date is not recorded as a calendar date".to_string());
    }
    if !record.review.is_empty() {
        reasons.push(format!(
            "The engagement review has {} unresolved item{}",
            record.review.len(),
            if record.review.len() == 1 { "" } else { "s" }
        ));
    }
    EngagementReadiness {
        ready: reasons.is_empty(),
        reasons,
        signing_date,
    }
}

/// Read the engagement record, if the folder has one.
pub fn load_engagement(folder: &Path) -> Result<Option<EngagementRecord>, String> {
    let path = folder.join(ENGAGEMENT_DIR).join(ENGAGEMENT_RECORD);
    if !path.is_file() {
        return Ok(None);
    }
    let text = fs::read_to_string(&path)
        .map_err(|error| format!("Failed to read {}: {}", path.display(), error))?;
    serde_json::from_str(&text).map(Some).map_err(|error| {
        format!(
            "{} is not a readable engagement record: {}",
            path.display(),
            error
        )
    })
}

/// The result of reading the engagement folder again.
#[derive(Debug, Serialize)]
pub struct EngagementDetection {
    pub ready: bool,
    pub signed_engagement: bool,
    pub payment_received: bool,
    pub signing_date: String,
    pub review: Vec<EngagementReviewItem>,
    pub record_path: Option<String>,
    pub message: String,
}

fn python_binary() -> String {
    std::env::var("LILY_PYTHON")
        .ok()
        .filter(|value| !value.trim().is_empty())
        .unwrap_or_else(|| "python3".to_string())
}

/// Run the engagement reading script and report the record it leaves behind.
#[command]
pub fn detect_client_engagement(
    working_dir: String,
    agent_repo_dir: Option<String>,
    agent_model: Option<String>,
    api_key: Option<String>,
) -> Result<EngagementDetection, String> {
    detect_client_engagement_with(
        working_dir,
        agent_repo_dir,
        agent_model,
        api_key,
        &SyncPolicy::from_settings(),
    )
}

fn detect_client_engagement_with(
    working_dir: String,
    agent_repo_dir: Option<String>,
    agent_model: Option<String>,
    api_key: Option<String>,
    sync: &SyncPolicy,
) -> Result<EngagementDetection, String> {
    let folder = PathBuf::from(&working_dir);
    if !folder.is_dir() {
        return Err(format!("Client folder not found: {}", working_dir));
    }
    if let Some(message) = sync.blocking_message(&folder) {
        return Err(message);
    }
    let engagement = folder.join(ENGAGEMENT_DIR);
    if !engagement.is_dir() {
        return Err(format!(
            "No {} in {}; organize the folder first",
            ENGAGEMENT_DIR,
            folder.display()
        ));
    }
    let repository = repository(agent_repo_dir)?;
    let script = repository.join("scripts/engagement_agent.py");
    if !script.is_file() {
        return Err(format!(
            "The engagement reading script was not found under {}",
            repository.display()
        ));
    }
    let mut command = Command::new(python_binary());
    command
        .arg(&script)
        .arg("--client-dir")
        .arg(&folder)
        .arg("--timeout")
        .arg(ENGAGEMENT_TIMEOUT);
    if let Some(model) = agent_model
        .as_deref()
        .filter(|value| !value.trim().is_empty())
    {
        command.arg("--model").arg(model);
    }
    if let Some(key) = api_key.as_deref().filter(|value| !value.trim().is_empty()) {
        command.env("OLLAMA_API_KEY", key);
    }
    let output = command
        .output()
        .map_err(|error| format!("Failed to start the engagement reading script: {}", error))?;
    if !output.status.success() {
        let stderr = String::from_utf8_lossy(&output.stderr);
        let stdout = String::from_utf8_lossy(&output.stdout);
        return Err(format!(
            "The engagement reading failed: {}{}",
            stderr.trim(),
            if stdout.trim().is_empty() {
                String::new()
            } else {
                format!("\n{}", stdout.trim())
            }
        ));
    }
    let record = load_engagement(&folder)?;
    let readiness = readiness(record.as_ref());
    let record_path = record.as_ref().map(|_| {
        engagement
            .join(ENGAGEMENT_RECORD)
            .to_string_lossy()
            .to_string()
    });
    let message = if readiness.ready {
        "Engagement is ready.".to_string()
    } else {
        "Engagement files read; drafting is still held.".to_string()
    };
    Ok(EngagementDetection {
        ready: readiness.ready,
        signed_engagement: record
            .as_ref()
            .map(|value| value.signed_engagement)
            .unwrap_or(false),
        payment_received: record
            .as_ref()
            .map(|value| value.payment_received)
            .unwrap_or(false),
        signing_date: record
            .as_ref()
            .map(|value| value.signing_date.clone())
            .unwrap_or_default(),
        review: record.map(|value| value.review).unwrap_or_default(),
        record_path,
        message,
    })
}

#[cfg(test)]
mod tests {
    use super::*;
    use uuid::Uuid;

    fn ready_record() -> EngagementRecord {
        EngagementRecord {
            schema_version: 1,
            signed_engagement: true,
            payment_received: true,
            signing_date: "2026-12-02".to_string(),
            ..EngagementRecord::default()
        }
    }

    #[test]
    fn readiness_needs_both_facts_a_valid_date_and_no_review() {
        let readiness = readiness(Some(&ready_record()));
        assert!(readiness.ready, "{:?}", readiness.reasons);
        assert_eq!(Some("2026-12-02".to_string()), readiness.signing_date);

        let mut unsigned = ready_record();
        unsigned.signed_engagement = false;
        assert!(!readiness_fn(&unsigned).ready);

        let mut unpaid = ready_record();
        unpaid.payment_received = false;
        assert!(!readiness_fn(&unpaid).ready);

        let mut undated = ready_record();
        undated.signing_date = String::new();
        assert!(!readiness_fn(&undated).ready);

        let mut reviewed = ready_record();
        reviewed.review.push(EngagementReviewItem {
            field: Some("payment_received".to_string()),
            note: "The receipt may be from a different matter.".to_string(),
            source: Some("Lily".to_string()),
        });
        assert!(!readiness_fn(&reviewed).ready);
    }

    fn readiness_fn(record: &EngagementRecord) -> EngagementReadiness {
        readiness(Some(record))
    }

    #[test]
    fn a_missing_record_is_not_ready() {
        let readiness = readiness(None);
        assert!(!readiness.ready);
        assert!(readiness.reasons.join("\n").contains("Engagement.json"));
    }

    #[test]
    fn only_a_calendar_date_counts_as_a_signing_date() {
        assert!(is_iso_date("2026-12-02"));
        assert!(is_iso_date("2024-02-29"));
        assert!(!is_iso_date("2026-2-2"));
        assert!(!is_iso_date("2026-13-02"));
        assert!(!is_iso_date(""));
    }

    #[test]
    fn an_attorney_edited_record_reads_without_extra_fields() {
        let folder = std::env::temp_dir().join(format!("lily-engagement-{}", Uuid::new_v4()));
        fs::create_dir_all(folder.join(ENGAGEMENT_DIR)).unwrap();
        fs::write(
            folder.join(ENGAGEMENT_DIR).join(ENGAGEMENT_RECORD),
            r#"{
                "schema_version": 1,
                "signed_engagement": true,
                "payment_received": true,
                "signing_date": "2026-12-02",
                "sources": {"signed_engagement": [], "payment_received": [], "signing_date": []},
                "review": [],
                "source_files": [],
                "attorney_note": "Verified with the client"
            }"#,
        )
        .unwrap();

        let record = load_engagement(&folder).unwrap().expect("a record");
        assert!(readiness(Some(&record)).ready);
        let _ = fs::remove_dir_all(&folder);
    }

    #[cfg(unix)]
    #[test]
    fn detection_runs_the_script_and_returns_its_record() {
        use std::os::unix::fs::PermissionsExt;

        let root = std::env::temp_dir().join(format!("lily-engagement-run-{}", Uuid::new_v4()));
        let client = root.join("client");
        let repository = root.join("repo");
        fs::create_dir_all(client.join(ENGAGEMENT_DIR)).unwrap();
        fs::create_dir_all(repository.join("scripts")).unwrap();
        fs::write(repository.join("scripts/lily"), b"#!/bin/sh\n").unwrap();
        let script = repository.join("scripts/engagement_agent.py");
        fs::write(
            &script,
            r#"#!/usr/bin/env python3
import json, pathlib, sys
folder = pathlib.Path(sys.argv[sys.argv.index("--client-dir") + 1])
record = {
    "schema_version": 1,
    "signed_engagement": True,
    "payment_received": True,
    "signing_date": "2026-12-02",
    "sources": {},
    "review": [],
    "source_files": [],
}
(folder / "2 - Engagement" / "Engagement.json").write_text(json.dumps(record))
print(json.dumps({"status": "read", "ready": True}))
"#,
        )
        .unwrap();
        let mut permissions = fs::metadata(&script).unwrap().permissions();
        permissions.set_mode(0o755);
        fs::set_permissions(&script, permissions).unwrap();

        let detection = detect_client_engagement(
            client.to_string_lossy().to_string(),
            Some(repository.to_string_lossy().to_string()),
            None,
            None,
        )
        .unwrap();
        assert!(detection.ready);
        assert_eq!("2026-12-02", detection.signing_date);
        assert!(detection.message.contains("ready"));
        let _ = fs::remove_dir_all(&root);
    }

    #[cfg(unix)]
    #[test]
    fn a_dropbox_folder_that_is_not_up_to_date_is_never_read() {
        use std::os::unix::fs::PermissionsExt;

        let root = std::env::temp_dir().join(format!("lily-engagement-sync-{}", Uuid::new_v4()));
        let client = root.join("client");
        let repository = root.join("repo");
        fs::create_dir_all(client.join(ENGAGEMENT_DIR)).unwrap();
        fs::create_dir_all(repository.join("scripts")).unwrap();
        let marker = root.join("engagement-ran");
        let script = repository.join("scripts/engagement_agent.py");
        fs::write(
            &script,
            format!("#!/bin/sh\ntouch '{}'\n", marker.display()),
        )
        .unwrap();
        fs::set_permissions(&script, fs::Permissions::from_mode(0o755)).unwrap();

        let policy = SyncPolicy::holding(&root, "syncing", &client);

        let error = detect_client_engagement_with(
            client.to_string_lossy().to_string(),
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
