// SPDX-License-Identifier: AGPL-3.0-or-later
//! Turn approved drafts into the final PDFs that are ready for signature.
//!
//! `3 - Drafts` holds the revision copies the attorney reviews. Once a draft
//! is approved, the finals action accepts its tracked changes, converts the
//! clean document to PDF with headless LibreOffice, and files the PDF in
//! `4 - Finals`. A signed PDF is then filed in `5 - Signed`; the app never
//! writes a signed instrument itself.

use std::fs;
use std::path::{Path, PathBuf};
use std::process::Command;

use serde::{Deserialize, Serialize};
use tauri::command;

use crate::client_folders::{DRAFTS_DIR, FINALS_DIR, REVIEW_SUFFIX};
use crate::repository::repository;
use crate::sync::SyncPolicy;
use crate::tidy::has_revisions;

#[derive(Debug, Serialize)]
pub struct FinalsDocument {
    pub filename: String,
    pub path: String,
    /// Whether the draft still carries tracked changes that finals will accept.
    pub has_revisions: bool,
    /// The final PDF, when one is already filed.
    pub final_filed: bool,
    pub final_path: Option<String>,
    /// Why this draft cannot be read as a DOCX, when it cannot.
    pub problem: Option<String>,
}

#[derive(Debug, Deserialize)]
pub struct FinalsRequest {
    pub filename: String,
}

#[derive(Debug, Serialize)]
pub struct FinalsOutcome {
    pub filename: String,
    pub output: Option<String>,
    pub ok: bool,
    pub message: String,
}

/// The final PDF name for a draft, with the review marker removed.
fn final_name(filename: &str) -> String {
    let stem = Path::new(filename)
        .file_stem()
        .and_then(|value| value.to_str())
        .unwrap_or("Document");
    let base = stem.strip_suffix(REVIEW_SUFFIX).unwrap_or(stem);
    format!("{base}.pdf")
}

fn last_lines(text: &str, limit: usize) -> String {
    let trimmed = text.trim();
    if trimmed.len() <= limit {
        return trimmed.to_string();
    }
    let start = trimmed.len() - limit;
    let boundary = trimmed[start..]
        .find('\n')
        .map(|offset| start + offset + 1)
        .unwrap_or(start);
    trimmed[boundary..].trim().to_string()
}

/// The DOCX files in the drafts stage, with whether each has a final PDF.
fn draft_documents(folder: &Path) -> Result<Vec<FinalsDocument>, String> {
    let drafts = folder.join(DRAFTS_DIR);
    if drafts.is_symlink() || !drafts.is_dir() {
        return Ok(Vec::new());
    }
    let finals = folder.join(FINALS_DIR);
    let mut documents = Vec::new();
    let mut entries = fs::read_dir(&drafts)
        .map_err(|error| format!("Failed to read {}: {}", drafts.display(), error))?
        .collect::<Result<Vec<_>, _>>()
        .map_err(|error| format!("Failed to read {}: {}", drafts.display(), error))?;
    entries.sort_by_key(|entry| entry.file_name());
    for entry in entries {
        let path = entry.path();
        if !path.is_file() || path.is_symlink() {
            continue;
        }
        let filename = entry.file_name().to_string_lossy().to_string();
        if filename.starts_with('.') || !filename.to_lowercase().ends_with(".docx") {
            continue;
        }
        let (revisions, problem) = match has_revisions(&path) {
            Ok(value) => (value, None),
            Err(error) => (true, Some(error)),
        };
        let final_path = finals.join(final_name(&filename));
        let final_filed = final_path.is_file();
        documents.push(FinalsDocument {
            filename,
            path: path.to_string_lossy().to_string(),
            has_revisions: revisions,
            final_filed,
            final_path: final_filed.then(|| final_path.to_string_lossy().to_string()),
            problem,
        });
    }
    Ok(documents)
}

/// List the drafts the finals action can turn into signature-ready PDFs.
#[command]
pub fn plan_client_finals(working_dir: String) -> Result<Vec<FinalsDocument>, String> {
    let folder = PathBuf::from(&working_dir);
    if !folder.is_dir() {
        return Err(format!("Client folder not found: {}", working_dir));
    }
    draft_documents(&folder)
}

/// Convert the selected drafts into final PDFs, accepting tracked changes.
#[command]
pub fn finalize_client_documents(
    working_dir: String,
    documents: Vec<FinalsRequest>,
    agent_repo_dir: Option<String>,
) -> Result<Vec<FinalsOutcome>, String> {
    finalize_client_documents_with(working_dir, documents, agent_repo_dir, &SyncPolicy::from_env())
}

fn finalize_client_documents_with(
    working_dir: String,
    documents: Vec<FinalsRequest>,
    agent_repo_dir: Option<String>,
    sync: &SyncPolicy,
) -> Result<Vec<FinalsOutcome>, String> {
    let folder = PathBuf::from(&working_dir);
    if !folder.is_dir() {
        return Err(format!("Client folder not found: {}", working_dir));
    }
    if let Some(message) = sync.blocking_message(&folder) {
        return Err(message);
    }
    if documents.is_empty() {
        return Err("Select at least one draft to finalize".to_string());
    }
    let repository = repository(agent_repo_dir)?;
    let drafts = folder.join(DRAFTS_DIR);
    let finals = folder.join(FINALS_DIR);
    fs::create_dir_all(&finals)
        .map_err(|error| format!("Failed to create {}: {}", finals.display(), error))?;

    let mut outcomes = Vec::new();
    for document in documents {
        let filename = document.filename;
        let name = Path::new(&filename);
        if name.components().count() != 1 || name.file_name().is_none() {
            outcomes.push(FinalsOutcome {
                filename,
                output: None,
                ok: false,
                message: "Refused: the draft name is not a single file name".to_string(),
            });
            continue;
        }
        let source = drafts.join(&filename);
        if !source.is_file() || source.is_symlink() {
            outcomes.push(FinalsOutcome {
                filename,
                output: None,
                ok: false,
                message: format!("Draft not found: {}", source.display()),
            });
            continue;
        }
        let output = finals.join(final_name(&filename));
        let command = Command::new(repository.join("scripts/lily"))
            .arg("docx")
            .arg("final")
            .arg("--docx")
            .arg(&source)
            .arg("--output")
            .arg(&output)
            .output();
        let result = match command {
            Err(error) => Err(format!("Failed to start the finals workflow: {}", error)),
            Ok(output_result) if !output_result.status.success() => {
                let stderr = String::from_utf8_lossy(&output_result.stderr);
                let stdout = String::from_utf8_lossy(&output_result.stdout);
                Err(format!(
                    "{}{}",
                    last_lines(&stderr, 900),
                    if stdout.trim().is_empty() {
                        String::new()
                    } else {
                        format!("\n{}", last_lines(&stdout, 500))
                    }
                ))
            }
            Ok(_) => {
                if output.is_file() {
                    Ok(output)
                } else {
                    Err(format!(
                        "The finals workflow produced no PDF: {}",
                        output.display()
                    ))
                }
            }
        };
        match result {
            Ok(path) => outcomes.push(FinalsOutcome {
                filename,
                output: Some(path.to_string_lossy().to_string()),
                ok: true,
                message: path.to_string_lossy().to_string(),
            }),
            Err(message) => outcomes.push(FinalsOutcome {
                filename,
                output: None,
                ok: false,
                message,
            }),
        }
    }
    Ok(outcomes)
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::io::Write;
    use uuid::Uuid;

    fn temp_folder(label: &str) -> PathBuf {
        let folder =
            std::env::temp_dir().join(format!("lily-finals-{}-{}", label, Uuid::new_v4()));
        fs::create_dir_all(folder.join(DRAFTS_DIR)).unwrap();
        folder
    }

    fn write_docx(path: &Path, revisions: bool) {
        let file = fs::File::create(path).unwrap();
        let mut archive = zip::ZipWriter::new(file);
        archive
            .start_file(
                "word/document.xml",
                zip::write::SimpleFileOptions::default(),
            )
            .unwrap();
        let body = if revisions {
            "<w:document><w:body><w:p><w:ins w:id=\"1\" w:author=\"Lily\" w:date=\"2026-12-01T00:00:00Z\"><w:r><w:t>Name</w:t></w:r></w:ins></w:p></w:body></w:document>"
        } else {
            "<w:document><w:body><w:p><w:r><w:t>Name</w:t></w:r></w:p></w:body></w:document>"
        };
        archive.write_all(body.as_bytes()).unwrap();
        archive.finish().unwrap();
    }

    #[test]
    fn final_names_drop_the_review_marker() {
        assert_eq!("Will - Client.pdf", final_name("Will - Client (review).docx"));
        assert_eq!("Will - Client.pdf", final_name("Will - Client.docx"));
    }

    #[test]
    fn planning_lists_drafts_and_reports_a_filed_final() {
        let folder = temp_folder("plan");
        write_docx(&folder.join(DRAFTS_DIR).join("Will - Client (review).docx"), true);
        write_docx(&folder.join(DRAFTS_DIR).join("GPOA - Client.docx"), false);
        fs::create_dir_all(folder.join(FINALS_DIR)).unwrap();
        fs::write(
            folder.join(FINALS_DIR).join("GPOA - Client.pdf"),
            b"%PDF",
        )
        .unwrap();

        let documents = plan_client_finals(folder.to_string_lossy().to_string()).unwrap();
        assert_eq!(2, documents.len());
        let will = documents
            .iter()
            .find(|document| document.filename.starts_with("Will"))
            .unwrap();
        assert!(will.has_revisions);
        assert!(!will.final_filed);
        let gpoa = documents
            .iter()
            .find(|document| document.filename.starts_with("GPOA"))
            .unwrap();
        assert!(!gpoa.has_revisions);
        assert!(gpoa.final_filed);
        let _ = fs::remove_dir_all(&folder);
    }

    #[cfg(unix)]
    #[test]
    fn finalizing_runs_the_cli_and_reports_the_pdf() {
        use std::os::unix::fs::PermissionsExt;

        let folder = temp_folder("run");
        let repository = folder.join("repo");
        fs::create_dir_all(repository.join("scripts")).unwrap();
        let cli = repository.join("scripts/lily");
        fs::write(
            &cli,
            r#"#!/usr/bin/env python3
import pathlib, sys
args = sys.argv[1:]
output = pathlib.Path(args[args.index("--output") + 1])
output.write_bytes(b"%PDF final")
"#,
        )
        .unwrap();
        fs::set_permissions(&cli, fs::Permissions::from_mode(0o755)).unwrap();
        write_docx(&folder.join(DRAFTS_DIR).join("Will - Client (review).docx"), true);

        let outcomes = finalize_client_documents_with(
            folder.to_string_lossy().to_string(),
            vec![FinalsRequest {
                filename: "Will - Client (review).docx".to_string(),
            }],
            Some(repository.to_string_lossy().to_string()),
            &SyncPolicy::new("/lily-no-dropbox-root", "lily-no-dropbox-cli"),
        )
        .unwrap();
        assert!(outcomes[0].ok, "{}", outcomes[0].message);
        assert!(folder
            .join(FINALS_DIR)
            .join("Will - Client.pdf")
            .is_file());
        let _ = fs::remove_dir_all(&folder);
    }

    #[test]
    fn a_name_outside_the_drafts_folder_is_refused() {
        let folder = temp_folder("refuse");
        let repository = folder.join("repo");
        fs::create_dir_all(repository.join("scripts")).unwrap();
        fs::write(repository.join("scripts/lily"), b"#!/bin/sh\n").unwrap();
        let outcomes = finalize_client_documents_with(
            folder.to_string_lossy().to_string(),
            vec![FinalsRequest {
                filename: "../Outside.docx".to_string(),
            }],
            Some(repository.to_string_lossy().to_string()),
            &SyncPolicy::new("/lily-no-dropbox-root", "lily-no-dropbox-cli"),
        )
        .unwrap();
        assert!(!outcomes[0].ok);
        assert!(outcomes[0].message.contains("single file name"), "{}", outcomes[0].message);
        let _ = fs::remove_dir_all(&folder);
    }
}
