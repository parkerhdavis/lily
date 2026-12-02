// SPDX-License-Identifier: AGPL-3.0-or-later
//! The file-level actions the app performs: draft from a questionnaire.
//!
//! A client folder is the record. Nothing here stores client state: the
//! questionnaire in the folder supplies the facts, the template library
//! supplies the documents, and the finished review copies are written into the
//! folder's drafts directory.

use std::fs;
use std::path::{Path, PathBuf};
use std::process::Command;

use serde::{Deserialize, Serialize};
use tauri::{AppHandle, Emitter};
use uuid::Uuid;

use crate::docx_agent::repository;
use crate::pdf_questionnaire::{build_client_lily, preview_pdf_questionnaire};

const DRAFTS_DIRECTORY: &str = "1 - Drafts";
const REVIEW_SUFFIX: &str = " (review)";
const DEFAULT_MODEL: &str = "deepseek-v4.1-flash:1017#low";
const DRAFT_TIMEOUT: &str = "1800";

#[derive(Debug, Serialize)]
pub struct PlannedDocument {
	pub id: String,
	pub template_rel_path: String,
	pub label: String,
	pub filename: String,
	pub client_key: Option<String>,
	pub draft_ready: bool,
}

#[derive(Debug, Deserialize)]
pub struct DraftRequest {
	pub template_rel_path: String,
	pub filename: String,
}

#[derive(Debug, Serialize, Clone)]
pub struct DraftProgress {
	pub index: usize,
	pub total: usize,
	pub filename: String,
	pub state: String,
	pub message: String,
}

#[derive(Debug, Serialize)]
pub struct DraftOutcome {
	pub filename: String,
	pub output: Option<String>,
	pub ok: bool,
	pub message: String,
}

/// The label shown for a template in the draft list.
fn document_label(template_rel_path: &str) -> String {
	let stem = Path::new(template_rel_path)
		.file_stem()
		.and_then(|value| value.to_str())
		.unwrap_or("Document");
	stem.trim_end_matches(" Template").to_string()
}

/// The review copy's file name, e.g. `Last Will - Jessie Flanagan (review).docx`.
fn review_filename(filename: &str) -> String {
	let path = Path::new(filename);
	let stem = path
		.file_stem()
		.and_then(|value| value.to_str())
		.unwrap_or("Document");
	format!("{stem}{REVIEW_SUFFIX}.docx")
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

/// List the documents a folder's questionnaire calls for, in drafting order.
#[tauri::command]
pub fn plan_client_documents(
    working_dir: String,
    templates_dir: String,
) -> Result<Vec<PlannedDocument>, String> {
	let folder = PathBuf::from(&working_dir);
	if !folder.is_dir() {
		return Err(format!("Client folder not found: {}", working_dir));
	}
	let questionnaire = folder.join("Questionnaire.pdf");
	if !questionnaire.is_file() {
		return Err(format!(
			"No Questionnaire.pdf in {}",
			folder.display()
		));
	}
	let templates = PathBuf::from(&templates_dir);
	if !templates.is_dir() {
		return Err(format!("Template library not found: {}", templates_dir));
	}
	let preview = preview_pdf_questionnaire(questionnaire.to_string_lossy().to_string())?;
	let lily = build_client_lily(&preview, "Questionnaire.pdf");
	let mut planned = Vec::new();
	for requirement in lily.required_documents {
		let filename = requirement
			.proposed_filename
			.clone()
			.unwrap_or_else(|| {
				let stem = Path::new(&requirement.template_rel_path)
					.file_stem()
					.and_then(|value| value.to_str())
					.unwrap_or("Document");
				format!("{stem}.docx")
			});
		planned.push(PlannedDocument {
			id: requirement.id,
			label: document_label(&requirement.template_rel_path),
			template_rel_path: requirement.template_rel_path,
			filename,
			client_key: requirement.client_key,
			draft_ready: requirement.draft_ready,
		});
	}
	Ok(planned)
}

fn drafts_directory(folder: &Path) -> Result<PathBuf, String> {
	let drafts = folder.join(DRAFTS_DIRECTORY);
	fs::create_dir_all(&drafts)
		.map_err(|error| format!("Failed to create {}: {}", drafts.display(), error))?;
	Ok(drafts)
}

/// Draft each selected document and file its review copy in the client folder.
#[tauri::command]
pub fn draft_client_documents(
	app: AppHandle,
	working_dir: String,
	templates_dir: String,
	documents: Vec<DraftRequest>,
	api_key: Option<String>,
	agent_repo_dir: Option<String>,
	agent_model: Option<String>,
) -> Result<Vec<DraftOutcome>, String> {
	run_drafts(
		working_dir,
		templates_dir,
		documents,
		api_key,
		agent_repo_dir,
		agent_model,
		|progress| {
			let _ = app.emit("draft-progress", progress);
		},
	)
}

/// The drafting loop, with progress reported through the caller.
fn run_drafts<F>(
	working_dir: String,
	templates_dir: String,
	documents: Vec<DraftRequest>,
	api_key: Option<String>,
	agent_repo_dir: Option<String>,
	agent_model: Option<String>,
	mut announce: F,
) -> Result<Vec<DraftOutcome>, String>
where
	F: FnMut(DraftProgress),
{
	let folder = PathBuf::from(&working_dir);
	if !folder.is_dir() {
		return Err(format!("Client folder not found: {}", working_dir));
	}
	if !folder.join("Questionnaire.pdf").is_file() {
		return Err(format!("No Questionnaire.pdf in {}", folder.display()));
	}
	if documents.is_empty() {
		return Err("Select at least one document to draft".to_string());
	}
	let templates = PathBuf::from(&templates_dir);
	let repository = repository(agent_repo_dir)?;
	let drafts = drafts_directory(&folder)?;
	let job_root = repository
		.join(".tmp")
		.join("app-drafts")
		.join(Uuid::new_v4().to_string());
	fs::create_dir_all(&job_root)
		.map_err(|error| format!("Failed to create {}: {}", job_root.display(), error))?;

	let total = documents.len();
	let mut outcomes = Vec::new();
	for (index, document) in documents.into_iter().enumerate() {
		let base = templates.join(&document.template_rel_path);
		let position = index + 1;
		let mut report = |state: &str, message: &str| {
			announce(DraftProgress {
				index: position,
				total,
				filename: document.filename.clone(),
				state: state.to_string(),
				message: message.to_string(),
			});
		};
		if !base.is_file() {
			let message = format!("Template not found: {}", base.display());
			report("failed", &message);
			outcomes.push(DraftOutcome {
				filename: document.filename,
				output: None,
				ok: false,
				message,
			});
			continue;
		}
		report("running", "Drafting");
		let job = job_root.join(format!("{position:02}"));
		let mut command = Command::new(repository.join("scripts/lily"));
		command
			.arg("docx")
			.arg("draft-agent")
			.arg("--base")
			.arg(&base)
			.arg("--client-dir")
			.arg(&folder)
			.arg("--output-dir")
			.arg(&job)
			.arg("--agent-backend")
			.arg("ollama")
			.arg("--agent-model")
			.arg(
				agent_model
					.as_deref()
					.filter(|value| !value.trim().is_empty())
					.unwrap_or(DEFAULT_MODEL),
			)
			.arg("--timeout")
			.arg(DRAFT_TIMEOUT);
		if let Some(key) = api_key.as_deref().filter(|value| !value.trim().is_empty()) {
			command.env("OLLAMA_API_KEY", key);
		}
		let output = command.output();
		let result = match output {
			Err(error) => Err(format!("Failed to start the drafting workflow: {}", error)),
			Ok(output) if !output.status.success() => {
				let stderr = String::from_utf8_lossy(&output.stderr);
				let stdout = String::from_utf8_lossy(&output.stdout);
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
				let review_copy = job.join("review-copy.docx");
				let destination = drafts.join(review_filename(&document.filename));
				fs::copy(&review_copy, &destination)
					.map_err(|error| format!("Failed to file the review copy: {}", error))
					.map(|_| destination)
			}
		};
		match result {
			Ok(destination) => {
				let message = destination.to_string_lossy().to_string();
				report("done", &message);
				outcomes.push(DraftOutcome {
					filename: document.filename,
					output: Some(message.clone()),
					ok: true,
					message,
				});
			}
			Err(message) => {
				report("failed", &message);
				outcomes.push(DraftOutcome {
					filename: document.filename,
					output: None,
					ok: false,
					message,
				});
			}
		}
	}
	Ok(outcomes)
}

#[cfg(test)]
mod tests {
	use super::*;

	#[test]
	fn review_names_keep_the_draft_name_and_mark_the_copy() {
		assert_eq!(
			"Last Will - Jessie Flanagan (review).docx",
			review_filename("Last Will - Jessie Flanagan.docx")
		);
		assert_eq!(
			"GPOA - Timothy Flanagan (review).docx",
			review_filename("GPOA - Timothy Flanagan.docx")
		);
	}

	#[test]
	fn labels_drop_the_template_suffix() {
		assert_eq!(
			"Last Will and Testament",
			document_label("03 - Will Templates/Last Will and Testament Template.docx")
		);
		assert_eq!(
			"GPOA",
			document_label("02 - Power of Attorney and Medical Templates/GPOA Template.docx")
		);
	}

	#[cfg(unix)]
	#[test]
	fn a_drafted_document_is_filed_as_a_review_copy() {
		use std::os::unix::fs::PermissionsExt;

		let root = std::env::temp_dir().join(format!("lily-draft-action-{}", Uuid::new_v4()));
		let client = root.join("client");
		let templates = root.join("templates");
		let repository = root.join("repo");
		fs::create_dir_all(&client).unwrap();
		fs::create_dir_all(&templates).unwrap();
		fs::create_dir_all(repository.join("scripts")).unwrap();
		fs::write(client.join("Questionnaire.pdf"), b"%PDF-1.4").unwrap();
		fs::write(templates.join("Will Template.docx"), b"template").unwrap();
		let cli = repository.join("scripts/lily");
		fs::write(
			&cli,
			"#!/usr/bin/env python3\nimport pathlib, sys\nout = pathlib.Path(sys.argv[sys.argv.index('--output-dir') + 1])\nout.mkdir(parents=True, exist_ok=True)\n(out / 'review-copy.docx').write_bytes(b'review')\n",
		)
		.unwrap();
		fs::set_permissions(&cli, fs::Permissions::from_mode(0o755)).unwrap();

		let progress = std::cell::RefCell::new(Vec::new());
		let outcomes = run_drafts(
			client.to_string_lossy().to_string(),
			templates.to_string_lossy().to_string(),
			vec![DraftRequest {
				template_rel_path: "Will Template.docx".to_string(),
				filename: "Will - Client.docx".to_string(),
			}],
			None,
			Some(repository.to_string_lossy().to_string()),
			None,
			|update| progress.borrow_mut().push(update.state),
		)
		.unwrap();

		assert!(outcomes[0].ok);
		let filed = client
			.join(DRAFTS_DIRECTORY)
			.join("Will - Client (review).docx");
		assert_eq!(b"review", fs::read(&filed).unwrap().as_slice());
		assert_eq!(vec!["running", "done"], progress.into_inner());
		let _ = fs::remove_dir_all(&root);
	}

	#[test]
	fn long_failure_text_keeps_its_tail() {
		let text = format!("{}\nfinal line", "x".repeat(2000));
		let kept = last_lines(&text, 100);
		assert!(kept.ends_with("final line"));
		assert!(kept.len() <= 100);
	}
}
