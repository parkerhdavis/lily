// SPDX-License-Identifier: AGPL-3.0-or-later
//! The file-level actions the app performs: draft from a questionnaire.
//!
//! A client folder is the record. Nothing here stores client state: the
//! questionnaire in the folder supplies the facts, the engagement record says
//! whether drafting may start, the template library supplies the documents,
//! and the finished review copies are written into the folder's drafts stage.

use std::fs;
use std::path::{Path, PathBuf};
use std::process::Command;

use chrono::Datelike;
use serde::{Deserialize, Serialize};
use serde_json::Value;
use tauri::{AppHandle, Emitter};
use uuid::Uuid;

use crate::client_folders::{
    current_questionnaire, stage_folder, DRAFTS_STAGE, LETTER_DATE_GUIDANCE, PREPARATION_DIR,
    PREPARATION_NOTES, QUESTIONNAIRE_ANSWERS, QUESTIONNAIRE_VALIDATION, REVIEW_NOTES,
    SIGNING_DATE_GUIDANCE,
};
use crate::client_names::{with_status_suffix, DRAFT_SUFFIX, READY_SUFFIX};
use crate::repository::repository;
use crate::engagement;
use crate::lily_file::LilyFile;
use crate::pdf_questionnaire::{build_client_lily, preview_pdf_questionnaire};
use crate::provenance::sha256_hex;
use crate::sync::SyncPolicy;

const DEFAULT_MODEL: &str = "deepseek-v4.1-flash:1017#low";
const DRAFT_TIMEOUT: &str = "1800";

#[derive(Debug, Serialize)]
pub struct PlannedDocument {
	pub id: String,
	pub template_rel_path: String,
	pub label: String,
	pub filename: String,
	/// The file already in the stage, when one is filed.
	pub filed_name: Option<String>,
	pub client_key: Option<String>,
	pub draft_ready: bool,
	/// `preparation` for the unsigned engagement letter, `drafts` otherwise.
	pub stage: String,
	/// Whether the stage's filed copy already exists.
	pub review_filed: bool,
}

/// The documents a folder calls for, and the file gate that holds them.
#[derive(Debug, Serialize)]
pub struct DraftPlan {
	pub documents: Vec<PlannedDocument>,
	pub ready: bool,
	pub signing_date: String,
	/// A readable account of every reason drafting is held, empty when ready.
	pub gate: String,
	/// The prior run's review notes, when the drafts stage holds them.
	pub review_notes: Option<String>,
}

#[derive(Debug, Deserialize)]
pub struct DraftRequest {
	pub template_rel_path: String,
	pub filename: String,
}

/// The settings a drafting run needs from the app.
#[derive(Debug, Clone, Default)]
struct DraftSettings {
	api_key: Option<String>,
	agent_repo_dir: Option<String>,
	agent_model: Option<String>,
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
	pub skipped: bool,
	pub message: String,
}

/// The reasons drafting is held, derived from the folder's own files.
#[derive(Debug, Clone, Default)]
struct DraftGate {
	ready: bool,
	signing_date: String,
	gate: String,
}

struct DraftRecord {
	template_rel_path: String,
	outcome: DraftOutcome,
	job: Option<PathBuf>,
}

/// The label shown for a template in the draft list.
fn document_label(template_rel_path: &str) -> String {
	let stem = Path::new(template_rel_path)
		.file_stem()
		.and_then(|value| value.to_str())
		.unwrap_or("Document");
	stem.trim_end_matches(" Template").to_string()
}

/// The draft's file name, e.g. `Last Will - Jessie Flanagan (draft).docx`.
fn draft_filename(filename: &str) -> String {
	let path = Path::new(filename);
	let stem = path
		.file_stem()
		.and_then(|value| value.to_str())
		.unwrap_or("Document");
	let extension = path
		.extension()
		.and_then(|value| value.to_str())
		.unwrap_or("docx");
	format!("{}.{extension}", with_status_suffix(stem, DRAFT_SUFFIX))
}

/// The signature-ready PDF's file name, e.g. `Last Will - Jessie Flanagan (ready).pdf`.
fn ready_filename(filename: &str) -> String {
	let stem = Path::new(filename)
		.file_stem()
		.and_then(|value| value.to_str())
		.unwrap_or("Document");
	format!("{}.pdf", with_status_suffix(stem, READY_SUFFIX))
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

fn human_date(iso: &str) -> Option<String> {
	let date = chrono::NaiveDate::parse_from_str(iso, "%Y-%m-%d").ok()?;
	let month = match date.month() {
		1 => "January",
		2 => "February",
		3 => "March",
		4 => "April",
		5 => "May",
		6 => "June",
		7 => "July",
		8 => "August",
		9 => "September",
		10 => "October",
		11 => "November",
		_ => "December",
	};
	Some(format!("{} {}, {}", month, date.day(), date.year()))
}

/// The guidance file a job hands the drafting agent, so every document dates
/// the client's signature the same way.
fn signing_date_guidance_text(iso: &str) -> String {
	match human_date(iso) {
		Some(written) => format!(
			"# Signing Date\n\n- ISO: {iso}\n- Written: {written}\n\nUse this date wherever a document dates the client's signature.\n"
		),
		None => String::new(),
	}
}

/// The guidance file a preparation job hands the agent, so the engagement
/// letter carries the date it is sent.
fn letter_date_guidance_text(iso: &str) -> String {
	match human_date(iso) {
		Some(written) => format!(
			"# Letter Date\n\n- ISO: {iso}\n- Written: {written}\n\nUse this date as the date the engagement letter is sent.\n"
		),
		None => String::new(),
	}
}

/// Whether one questionnaire review item has been settled by the attorney.
fn review_item_resolved(item: &Value) -> bool {
	item.get("resolved")
		.and_then(Value::as_bool)
		.unwrap_or(false)
		|| item
			.get("status")
			.and_then(Value::as_str)
			.map(|status| status.eq_ignore_ascii_case("resolved"))
			.unwrap_or(false)
}

/// The questionnaire answers' unresolved review items, if the answers exist.
fn questionnaire_reviews(folder: &Path) -> Result<Vec<String>, String> {
	let path = folder.join(PREPARATION_DIR).join(QUESTIONNAIRE_ANSWERS);
	if !path.is_file() {
		return Ok(Vec::new());
	}
	let text = fs::read_to_string(&path)
		.map_err(|error| format!("Failed to read {}: {}", path.display(), error))?;
	let answers: Value = serde_json::from_str(&text)
		.map_err(|error| format!("{} is not readable: {}", path.display(), error))?;
	let mut notes = Vec::new();
	for item in answers
		.get("review")
		.and_then(Value::as_array)
		.map(Vec::as_slice)
		.unwrap_or_default()
	{
		if review_item_resolved(item) {
			continue;
		}
		let note = item
			.get("note")
			.and_then(Value::as_str)
			.or_else(|| item.get("message").and_then(Value::as_str))
			.or_else(|| item.as_str())
			.map(str::to_string)
			.unwrap_or_else(|| item.to_string());
		notes.push(match item.get("field").and_then(Value::as_str) {
			Some(field) => format!("{}: {}", field, note),
			None => note,
		});
	}
	Ok(notes)
}

/// SHA-256 of a file, as the questionnaire converter writes it into its receipt.
fn file_sha256(path: &Path) -> Result<String, String> {
	let bytes = fs::read(path)
		.map_err(|error| format!("Failed to read {}: {}", path.display(), error))?;
	Ok(sha256_hex(&bytes))
}

/// Why the folder's questionnaire may not release drafting, or `None`.
///
/// The receipt is the converter's validation result made durable: it hashes
/// the built PDF and the answers it validated, so a folder can never draft from
/// answers the validator has not seen. A folder holding `Questionnaire.pdf` and
/// neither answers nor a receipt is a legacy folder and keeps the engagement-only
/// gate; a receipt without its answers holds drafting rather than passing as
/// legacy.
fn questionnaire_validation(folder: &Path) -> Option<String> {
	let directory = folder.join(PREPARATION_DIR);
	let answers = directory.join(QUESTIONNAIRE_ANSWERS);
	let receipt_path = directory.join(QUESTIONNAIRE_VALIDATION);
	if !answers.is_file() {
		if receipt_path.is_file() {
			return Some(format!(
				"{} is present but Questionnaire Answers.json is missing; rebuild the questionnaire so its receipt has answers to validate",
				QUESTIONNAIRE_VALIDATION
			));
		}
		return None;
	}
	let current = match current_questionnaire(folder) {
		Ok(current) => current,
		Err(error) => return Some(error),
	};
	let Some(pdf) = current.path() else {
		return current.problem.or_else(|| {
			Some(format!(
				"No current questionnaire is in {}",
				directory.display()
			))
		});
	};
	if !receipt_path.is_file() {
		return Some(format!(
			"No {} beside the questionnaire answers; rebuild the questionnaire so it validates before drafting",
			QUESTIONNAIRE_VALIDATION
		));
	}
	let receipt: Value = match fs::read_to_string(&receipt_path)
		.map_err(|error| format!("{} could not be read: {}", receipt_path.display(), error))
		.and_then(|text| {
			serde_json::from_str(&text)
				.map_err(|error| format!("{} is not readable: {}", receipt_path.display(), error))
		}) {
		Ok(value) => value,
		Err(error) => {
			return Some(format!("{}. Rebuild the questionnaire before drafting.", error));
		}
	};
	if receipt.get("ok").and_then(Value::as_bool) != Some(true) {
		let detail = receipt
			.get("mismatches")
			.and_then(Value::as_array)
			.map(|items| {
				items
					.iter()
					.filter_map(Value::as_str)
					.collect::<Vec<_>>()
					.join("; ")
			})
			.filter(|value| !value.is_empty())
			.or_else(|| {
				receipt
					.get("message")
					.and_then(Value::as_str)
					.map(str::trim)
					.filter(|value| !value.is_empty())
					.map(str::to_string)
			})
			.unwrap_or_else(|| "the validator did not accept the built form".to_string());
		return Some(format!(
			"The questionnaire did not validate: {}. Fix Questionnaire Answers.json and rebuild before drafting.",
			detail
		));
	}
	let answers_hash = match file_sha256(&answers) {
		Ok(value) => value,
		Err(error) => return Some(error),
	};
	if receipt.get("answers_sha256").and_then(Value::as_str) != Some(answers_hash.as_str()) {
		return Some(
			"Questionnaire Answers.json changed since the questionnaire was last validated; rebuild it before drafting"
				.to_string(),
		);
	}
	let questionnaire_hash = match file_sha256(pdf) {
		Ok(value) => value,
		Err(error) => return Some(error),
	};
	if receipt
		.get("questionnaire_sha256")
		.and_then(Value::as_str)
		!= Some(questionnaire_hash.as_str())
	{
		return Some(format!(
			"{} changed since it was last validated; rebuild it before drafting",
			pdf.file_name()
				.and_then(|value| value.to_str())
				.unwrap_or("The questionnaire")
		));
	}
	None
}

/// Evaluate the file gate for one document stage.
///
/// A preparation document is the unsigned engagement letter, so it needs a
/// validated questionnaire but not an engagement record. A review draft needs
/// the engagement record as well, because the clients must have signed and paid
/// before the substantive documents are prepared.
fn draft_gate(folder: &Path, sync: &SyncPolicy, stage: &str) -> DraftGate {
	let mut reasons = Vec::new();
	let mut signing_date = String::new();
	let sync_check = sync.check(folder);
	if !sync_check.ready {
		reasons.push(sync_check.message);
	}
	if stage != crate::client_folders::PREPARATION_STAGE {
		match engagement::load_engagement(folder) {
			Ok(record) => {
				let readiness = engagement::readiness(record.as_ref());
				if let Some(date) = readiness.signing_date.clone() {
					signing_date = date;
				}
				reasons.extend(readiness.reasons);
			}
			Err(error) => reasons.push(error),
		}
	}
	if let Some(reason) = questionnaire_validation(folder) {
		reasons.push(reason);
	}
	match questionnaire_reviews(folder) {
		Ok(reviews) if !reviews.is_empty() => {
			reasons.push(format!(
				"Questionnaire answers still have {} unresolved review item{}: {}",
				reviews.len(),
				if reviews.len() == 1 { "" } else { "s" },
				reviews.join("; ")
			));
		}
		Ok(_) => {}
		Err(error) => reasons.push(error),
	}
	DraftGate {
		ready: reasons.is_empty(),
		signing_date,
		gate: reasons.join("\n"),
	}
}

/// Build the structured plan from the client record the questionnaire produced.
fn build_draft_plan(
	folder: &Path,
	lily: &LilyFile,
	sync: &SyncPolicy,
	stage: &str,
) -> Result<DraftPlan, String> {
	let gate = draft_gate(folder, sync, stage);
	let stage_dir = folder.join(stage_folder(stage));
	let mut planned = Vec::new();
	for requirement in &lily.required_documents {
		if requirement.stage.as_str() != stage {
			continue;
		}
		let filename = requirement.proposed_filename.clone().unwrap_or_else(|| {
			let stem = Path::new(&requirement.template_rel_path)
				.file_stem()
				.and_then(|value| value.to_str())
				.unwrap_or("Document");
			format!("{stem}.docx")
		});
		let draft_path = stage_dir.join(draft_filename(&filename));
		let ready_path = stage_dir.join(ready_filename(&filename));
		let filed_path = if draft_path.is_file() {
			Some(draft_path)
		} else if stage == crate::client_folders::PREPARATION_STAGE && ready_path.is_file() {
			Some(ready_path)
		} else {
			None
		};
		let filed_name = filed_path
			.as_ref()
			.and_then(|path| path.file_name())
			.and_then(|name| name.to_str())
			.map(str::to_string);
		planned.push(PlannedDocument {
			id: requirement.id.clone(),
			label: document_label(&requirement.template_rel_path),
			template_rel_path: requirement.template_rel_path.clone(),
			filename,
			filed_name,
			client_key: requirement.client_key.clone(),
			draft_ready: requirement.draft_ready,
			stage: stage.to_string(),
			review_filed: filed_path.is_some(),
		});
	}
	let notes_name = if stage == crate::client_folders::PREPARATION_STAGE {
		PREPARATION_NOTES
	} else {
		REVIEW_NOTES
	};
	let review_notes = {
		let path = stage_dir.join(notes_name);
		path.is_file()
			.then(|| path.to_string_lossy().to_string())
	};
	Ok(DraftPlan {
		documents: planned,
		ready: gate.ready,
		signing_date: gate.signing_date,
		gate: gate.gate,
		review_notes,
	})
}

/// List one stage's documents for a folder's questionnaire, in drafting order.
#[tauri::command]
pub fn plan_client_documents(
	working_dir: String,
	templates_dir: String,
	stage: Option<String>,
) -> Result<DraftPlan, String> {
	let folder = PathBuf::from(&working_dir);
	if !folder.is_dir() {
		return Err(format!("Client folder not found: {}", working_dir));
	}
	let stage = stage.unwrap_or_else(|| DRAFTS_STAGE.to_string());
	let current = current_questionnaire(&folder)?;
	let questionnaire = match current.path() {
		Some(path) => path.to_path_buf(),
		None => {
			return Err(current.problem.clone().unwrap_or_else(|| {
				format!(
					"No questionnaire PDF in {}",
					folder.join(PREPARATION_DIR).display()
				)
			}));
		}
	};
	let questionnaire_name = questionnaire
		.file_name()
		.and_then(|value| value.to_str())
		.unwrap_or("Questionnaire.pdf");
	let templates = PathBuf::from(&templates_dir);
	if !templates.is_dir() {
		return Err(format!("Template library not found: {}", templates_dir));
	}
	let preview = preview_pdf_questionnaire(questionnaire.to_string_lossy().to_string())?;
	let lily = build_client_lily(&preview, questionnaire_name);
	build_draft_plan(&folder, &lily, &SyncPolicy::from_env(), &stage)
}

fn stage_directory(folder: &Path, stage: &str) -> Result<PathBuf, String> {
	let directory = folder.join(stage_folder(stage));
	fs::create_dir_all(&directory)
		.map_err(|error| format!("Failed to create {}: {}", directory.display(), error))?;
	Ok(directory)
}

/// The optional credentials and overrides a drafting run takes from the app.
#[derive(Debug, Clone, Default, Deserialize)]
pub struct DraftRunSettings {
	pub api_key: Option<String>,
	pub agent_repo_dir: Option<String>,
	pub agent_model: Option<String>,
}

/// Draft each selected document and file it in its lifecycle stage.
#[tauri::command]
pub fn draft_client_documents(
	app: AppHandle,
	working_dir: String,
	templates_dir: String,
	documents: Vec<DraftRequest>,
	stage: Option<String>,
	settings: DraftRunSettings,
) -> Result<Vec<DraftOutcome>, String> {
	run_drafts(
		working_dir,
		templates_dir,
		documents,
		stage.unwrap_or_else(|| DRAFTS_STAGE.to_string()),
		DraftSettings {
			api_key: settings.api_key,
			agent_repo_dir: settings.agent_repo_dir,
			agent_model: settings.agent_model,
		},
		|progress| {
			let _ = app.emit("draft-progress", progress);
		},
	)
}

/// The drafting loop, with the configured Dropbox policy and the caller's
/// progress reporting.
fn run_drafts<F>(
	working_dir: String,
	templates_dir: String,
	documents: Vec<DraftRequest>,
	stage: String,
	settings: DraftSettings,
	announce: F,
) -> Result<Vec<DraftOutcome>, String>
where
	F: FnMut(DraftProgress),
{
	run_drafts_with(
		working_dir,
		templates_dir,
		documents,
		settings,
		&stage,
		&SyncPolicy::from_env(),
		announce,
	)
}

/// The drafting loop, with the Dropbox policy and progress injection the
/// caller supplies.
fn run_drafts_with<F>(
	working_dir: String,
	templates_dir: String,
	documents: Vec<DraftRequest>,
	settings: DraftSettings,
	stage: &str,
	sync: &SyncPolicy,
	mut announce: F,
) -> Result<Vec<DraftOutcome>, String>
where
	F: FnMut(DraftProgress),
{
	let folder = PathBuf::from(&working_dir);
	if !folder.is_dir() {
		return Err(format!("Client folder not found: {}", working_dir));
	}
	let current = current_questionnaire(&folder)?;
	if let Some(problem) = current.problem.clone() {
		return Err(problem);
	}
	// The runner is independently invokable, so it re-checks the gate rather
	// than trusting the screen that called it.
	let gate = draft_gate(&folder, sync, stage);
	if !gate.ready {
		return Err(format!("Drafting is held at the file gate.\n{}", gate.gate));
	}
	if documents.is_empty() {
		return Err("Select at least one document to draft".to_string());
	}
	let templates = PathBuf::from(&templates_dir);
	if !templates.is_dir() {
		return Err(format!("Template library not found: {}", templates_dir));
	}
	let repository = repository(settings.agent_repo_dir.clone())?;
	let stage_dir = stage_directory(&folder, stage)?;
	let job_root = repository
		.join(".tmp")
		.join("app-drafts")
		.join(Uuid::new_v4().to_string());
	fs::create_dir_all(&job_root)
		.map_err(|error| format!("Failed to create {}: {}", job_root.display(), error))?;
	let preparation = stage == crate::client_folders::PREPARATION_STAGE;
	let letter_date = chrono::Utc::now().date_naive().to_string();
	let note_date = if preparation {
		letter_date.clone()
	} else {
		gate.signing_date.clone()
	};
	let (guidance_name, guidance_text) = if preparation {
		(
			LETTER_DATE_GUIDANCE,
			letter_date_guidance_text(&letter_date),
		)
	} else {
		(
			SIGNING_DATE_GUIDANCE,
			signing_date_guidance_text(&gate.signing_date),
		)
	};
	let signing_guidance = job_root.join(guidance_name);
	fs::write(&signing_guidance, guidance_text)
		.map_err(|error| format!("Failed to write {}: {}", signing_guidance.display(), error))?;
	let bundle_file = if preparation {
		"candidate.docx"
	} else {
		"review-copy.docx"
	};

	let total = documents.len();
	let mut records = Vec::new();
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
		let filed_name = draft_filename(&document.filename);
		let destination = stage_dir.join(&filed_name);
		let ready = stage_dir.join(ready_filename(&document.filename));
		let existing = if destination.is_file() {
			Some(destination.clone())
		} else if preparation && ready.is_file() {
			Some(ready)
		} else {
			None
		};
		if let Some(existing) = existing {
			let message = existing.to_string_lossy().to_string();
			report("skipped", &format!("Already filed: {}", message));
			records.push(DraftRecord {
				template_rel_path: document.template_rel_path,
				outcome: DraftOutcome {
					filename: document.filename,
					output: Some(message.clone()),
					ok: true,
					skipped: true,
					message,
				},
				job: None,
			});
			continue;
		}
		if !base.is_file() {
			let message = format!("Template not found: {}", base.display());
			report("failed", &message);
			records.push(DraftRecord {
				template_rel_path: document.template_rel_path,
				outcome: DraftOutcome {
					filename: document.filename,
					output: None,
					ok: false,
					skipped: false,
					message,
				},
				job: None,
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
			.arg("--guidance")
			.arg(&signing_guidance)
			.arg("--agent-model")
			.arg(
				settings
					.agent_model
					.as_deref()
					.filter(|value| !value.trim().is_empty())
					.unwrap_or(DEFAULT_MODEL),
			)
			.arg("--timeout")
			.arg(DRAFT_TIMEOUT);
		if let Some(key) = settings
			.api_key
			.as_deref()
			.filter(|value| !value.trim().is_empty())
		{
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
				let review_copy = job.join(bundle_file);
				fs::copy(&review_copy, &destination)
					.map_err(|error| format!("Failed to file the drafted document: {}", error))
					.map(|_| destination)
			}
		};
		match result {
			Ok(destination) => {
				let message = destination.to_string_lossy().to_string();
				report("done", &message);
				records.push(DraftRecord {
					template_rel_path: document.template_rel_path,
					outcome: DraftOutcome {
						filename: document.filename,
						output: Some(message.clone()),
						ok: true,
						skipped: false,
						message,
					},
					job: Some(job),
				});
			}
			Err(message) => {
				report("failed", &message);
				records.push(DraftRecord {
					template_rel_path: document.template_rel_path,
					outcome: DraftOutcome {
						filename: document.filename,
						output: None,
						ok: false,
						skipped: false,
						message,
					},
					job: Some(job),
				});
			}
		}
	}
	if records.iter().any(|record| !record.outcome.skipped) {
		write_review_notes(&stage_dir, &folder, &note_date, &records, stage)?;
	}
	Ok(records.into_iter().map(|record| record.outcome).collect())
}

fn bundle_summary(job: &Path) -> Option<String> {
	let text = fs::read_to_string(job.join("summary.md")).ok()?;
	let trimmed = text.trim();
	(!trimmed.is_empty()).then(|| trimmed.to_string())
}

/// The agent's flags, counted by severity, with one readable line each.
fn bundle_flags(job: &Path) -> (Vec<(String, String)>, [usize; 4]) {
	let mut flags = Vec::new();
	let mut counts = [0usize; 4];
	let Ok(text) = fs::read_to_string(job.join("flags.json")) else {
		return (flags, counts);
	};
	let Ok(items) = serde_json::from_str::<Vec<Value>>(&text) else {
		return (flags, counts);
	};
	for item in items {
		let severity = item
			.get("severity")
			.and_then(Value::as_str)
			.unwrap_or("info")
			.to_string();
		let message = item
			.get("message")
			.and_then(Value::as_str)
			.unwrap_or("")
			.to_string();
		let slot = match severity.as_str() {
			"error" => 0,
			"gap" => 1,
			"warning" => 2,
			_ => 3,
		};
		counts[slot] += 1;
		flags.push((severity, message));
	}
	(flags, counts)
}

fn readable_flags(job: &Path) -> Vec<String> {
	let (flags, counts) = bundle_flags(job);
	let mut lines = vec![format!(
		"- Agent flags: {} total ({} errors, {} gaps, {} warnings, {} info)",
		flags.len(),
		counts[0],
		counts[1],
		counts[2],
		counts[3]
	)];
	for (severity, message) in flags {
		lines.push(format!("  - {}: {}", severity, message));
	}
	lines
}

/// Write the run's own notes beside the drafts, covering every selected row.
fn write_review_notes(
	stage_dir: &Path,
	folder: &Path,
	signing_date: &str,
	records: &[DraftRecord],
	stage: &str,
) -> Result<PathBuf, String> {
	let preparation = stage == crate::client_folders::PREPARATION_STAGE;
	let completed = records
		.iter()
		.filter(|record| record.outcome.ok && !record.outcome.skipped)
		.count();
	let failed = records
		.iter()
		.filter(|record| !record.outcome.ok)
		.count();
	let skipped = records
		.iter()
		.filter(|record| record.outcome.skipped)
		.count();
	let date_line = if preparation {
		format!(
			"- Letter date: {}",
			human_date(signing_date)
				.map(|written| format!("{} ({})", written, signing_date))
				.unwrap_or_else(|| signing_date.to_string())
		)
	} else {
		format!(
			"- Signing date: {}",
			human_date(signing_date)
				.map(|written| format!("{} ({})", written, signing_date))
				.unwrap_or_else(|| signing_date.to_string())
		)
	};
	let mut lines = vec![
		if preparation {
			"# Preparation Notes".to_string()
		} else {
			"# Review Notes".to_string()
		},
		String::new(),
		format!("- Client folder: {}", folder.display()),
		date_line,
		format!(
			"- This run: {} completed, {} failed, {} already filed",
			completed, failed, skipped
		),
		String::new(),
	];
	for record in records {
		let outcome = &record.outcome;
		lines.push(format!("## {}", outcome.filename));
		lines.push(String::new());
		let filed_label = if preparation { "Filed" } else { "Review copy" };
		if outcome.skipped {
			lines.push("- Status: Already filed".to_string());
			if let Some(output) = outcome.output.as_deref() {
				lines.push(format!("- {}: {}", filed_label, output));
			}
		} else if outcome.ok {
			lines.push("- Status: Drafted".to_string());
			if let Some(output) = outcome.output.as_deref() {
				lines.push(format!("- {}: {}", filed_label, output));
			}
		} else {
			lines.push("- Status: Failed".to_string());
		}
		lines.push(format!("- Template: {}", record.template_rel_path));
		if let Some(job) = record.job.as_deref() {
			lines.push(format!("- Job bundle: {}", job.display()));
			match bundle_summary(job) {
				Some(summary) => {
					lines.push("- Agent summary:".to_string());
					lines.push(String::new());
					lines.push(summary);
				}
				None => lines.push("- Agent summary: none written".to_string()),
			}
			lines.extend(readable_flags(job));
		}
		if !outcome.ok {
			lines.push("- Message:".to_string());
			lines.push(String::new());
			lines.push(outcome.message.clone());
		}
		lines.push(String::new());
	}
	let path = stage_dir.join(if preparation {
		PREPARATION_NOTES
	} else {
		REVIEW_NOTES
	});
	fs::write(&path, lines.join("\n"))
		.map_err(|error| format!("Failed to write {}: {}", path.display(), error))?;
	Ok(path)
}

#[cfg(test)]
mod tests {
	use super::*;
	use crate::client_folders::{
		DRAFTS_DIR, FINALS_DIR, PREPARATION_DIR, QUESTIONNAIRE_ANSWERS, QUESTIONNAIRE_PDF,
		QUESTIONNAIRE_VALIDATION,
	};
    use crate::lily_file::{DocumentStage, DocumentStatus, RequiredDocument};
	#[cfg(unix)]
	use std::os::unix::fs::PermissionsExt;

	fn temp_root(label: &str) -> PathBuf {
		let root =
			std::env::temp_dir().join(format!("lily-draft-action-{}-{}", label, Uuid::new_v4()));
		fs::create_dir_all(&root).unwrap();
		root
	}

	fn questionnaire_dir(folder: &Path) -> PathBuf {
		let dir = folder.join(PREPARATION_DIR);
		fs::create_dir_all(&dir).unwrap();
		dir
	}

	fn ready_engagement(folder: &Path, signing_date: &str) {
		let engagement = folder.join(crate::client_folders::ENGAGEMENT_DIR);
		fs::create_dir_all(&engagement).unwrap();
		fs::write(
			engagement.join("Engagement.json"),
			format!(
				r#"{{"schema_version":1,"signed_engagement":true,"payment_received":true,"signing_date":"{}","sources":{{}},"review":[],"source_files":[]}}"#,
				signing_date
			),
		)
		.unwrap();
	}

	/// The converter's receipt, bound to the folder's current answers and PDF.
	fn write_receipt(folder: &Path, ok: bool) {
		let questionnaire = questionnaire_dir(folder);
		let answers = questionnaire.join(QUESTIONNAIRE_ANSWERS);
		let pdf = questionnaire.join(QUESTIONNAIRE_PDF);
		let answers_hash = crate::provenance::sha256_hex(&fs::read(&answers).unwrap());
		let questionnaire_hash = crate::provenance::sha256_hex(&fs::read(&pdf).unwrap());
		fs::write(
			questionnaire.join(QUESTIONNAIRE_VALIDATION),
			format!(
				r#"{{"schema_version":1,"ok":{},"status":"converted","page_count":13,"mismatches":[],"answers_sha256":"{}","questionnaire_sha256":"{}"}}"#,
				ok, answers_hash, questionnaire_hash
			),
		)
		.unwrap();
	}

	fn validated_questionnaire(folder: &Path) {
		let questionnaire = questionnaire_dir(folder);
		fs::write(questionnaire.join(QUESTIONNAIRE_PDF), b"%PDF-1.4 questionnaire").unwrap();
		fs::write(
			questionnaire.join(QUESTIONNAIRE_ANSWERS),
			r#"{"values":{},"checks":{},"review":[]}"#,
		)
		.unwrap();
		write_receipt(folder, true);
	}

	fn lily_with_documents(documents: Vec<(&str, &str)>) -> LilyFile {
		let mut lily = LilyFile::default();
		lily.required_documents = documents
			.into_iter()
			.map(|(template, filename)| RequiredDocument {
				id: format!("doc-{}", filename),
				template_rel_path: template.to_string(),
				status: DocumentStatus::NotStarted,
				document_filename: None,
				proposed_filename: Some(filename.to_string()),
				notes: String::new(),
				signed_artifacts: Vec::new(),
				client_key: None,
				draft_ready: true,
				stage: DocumentStage::Drafts,
			})
			.collect();
		lily
	}

	#[cfg(unix)]
	fn write_fake_cli(repository: &Path, body: &str) {
		fs::create_dir_all(repository.join("scripts")).unwrap();
		let cli = repository.join("scripts/lily");
		fs::write(&cli, body).unwrap();
		fs::set_permissions(&cli, fs::Permissions::from_mode(0o755)).unwrap();
	}

	/// A policy whose root is nowhere near a test folder, so no Dropbox call is
	/// made unless a test supplies its own.
	fn no_dropbox() -> SyncPolicy {
		SyncPolicy::new("/lily-no-dropbox-root", "lily-no-dropbox-cli")
	}

	/// A policy that reports Dropbox's answer for a folder without a process.
	fn dropbox_policy(root: &Path, status: &str, folder: &Path) -> SyncPolicy {
		SyncPolicy::holding(root, status, folder)
	}

	#[test]
	fn draft_names_keep_the_document_name_and_mark_the_copy() {
		assert_eq!(
			"Last Will - Jessie Flanagan (draft).docx",
			draft_filename("Last Will - Jessie Flanagan.docx")
		);
		assert_eq!(
			"GPOA - Timothy Flanagan (draft).docx",
			draft_filename("GPOA - Timothy Flanagan.docx")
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

	#[test]
	fn the_signing_date_guidance_carries_both_forms_of_the_date() {
		let text = signing_date_guidance_text("2026-12-02");
		assert!(text.contains("2026-12-02"));
		assert!(text.contains("December 2, 2026"));
		assert!(signing_date_guidance_text("not-a-date").is_empty());
	}

	#[test]
	fn planning_holds_documents_until_engagement_is_ready() {
		let root = temp_root("plan-gate");
		let client = root.join("client");
		fs::create_dir_all(&client).unwrap();
		let lily = lily_with_documents(vec![("Will Template.docx", "Will - Client.docx")]);

		let plan = build_draft_plan(&client, &lily, &no_dropbox(), "drafts").unwrap();
		assert!(!plan.ready);
		assert!(plan.gate.contains("Engagement.json"), "{}", plan.gate);

		ready_engagement(&client, "2026-12-02");
		let plan = build_draft_plan(&client, &lily, &no_dropbox(), "drafts").unwrap();
		assert!(plan.ready, "{}", plan.gate);
		assert_eq!("2026-12-02", plan.signing_date);
		assert!(plan.gate.is_empty());
		assert!(!plan.documents[0].review_filed);
		let _ = fs::remove_dir_all(&root);
	}

	#[cfg(unix)]
	#[test]
	fn planning_holds_a_dropbox_backed_folder_until_it_is_up_to_date() {
		let root = temp_root("plan-dropbox");
		let client = root.join("client");
		fs::create_dir_all(&client).unwrap();
		ready_engagement(&client, "2026-12-02");
		validated_questionnaire(&client);
		let lily = lily_with_documents(vec![("Will Template.docx", "Will - Client.docx")]);

		let syncing = dropbox_policy(&root, "syncing", &client);
		let plan = build_draft_plan(&client, &lily, &syncing, "drafts").unwrap();
		assert!(!plan.ready);
		assert!(plan.gate.contains("Dropbox reports \"syncing\""), "{}", plan.gate);
		assert!(plan.gate.contains("up to date"), "{}", plan.gate);

		let ready = dropbox_policy(&root, "up to date", &client);
		let plan = build_draft_plan(&client, &lily, &ready, "drafts").unwrap();
		assert!(plan.ready, "{}", plan.gate);
		let _ = fs::remove_dir_all(&root);
	}

	#[test]
	fn unresolved_questionnaire_reviews_hold_documents_that_are_otherwise_ready() {
		let root = temp_root("questionnaire-gate");
		let client = root.join("client");
		fs::create_dir_all(&client).unwrap();
		ready_engagement(&client, "2026-12-02");
		fs::write(questionnaire_dir(&client).join(QUESTIONNAIRE_PDF), b"%PDF-1.4 questionnaire").unwrap();
		fs::write(
			questionnaire_dir(&client).join(QUESTIONNAIRE_ANSWERS),
			r#"{"review":[{"field":"household.trust_name","note":"Confirm whether the plan includes a trust."}]}"#,
		)
		.unwrap();
		write_receipt(&client, true);
		let lily = lily_with_documents(vec![("Will Template.docx", "Will - Client.docx")]);

		let plan = build_draft_plan(&client, &lily, &no_dropbox(), "drafts").unwrap();
		assert!(!plan.ready);
		assert!(plan.gate.contains("household.trust_name"), "{}", plan.gate);

		// Settling the review item still requires the receipt to cover the
		// edited answers, so the receipt is rewritten with the new hash.
		fs::write(
			questionnaire_dir(&client).join(QUESTIONNAIRE_ANSWERS),
			r#"{"review":[{"field":"household.trust_name","note":"Settled with the client.","resolved":true}]}"#,
		)
		.unwrap();
		write_receipt(&client, true);
		let plan = build_draft_plan(&client, &lily, &no_dropbox(), "drafts").unwrap();
		assert!(plan.ready, "{}", plan.gate);
		let _ = fs::remove_dir_all(&root);
	}

	#[test]
	fn drafting_requires_a_validation_receipt_beside_the_answers() {
		let root = temp_root("receipt-missing");
		let client = root.join("client");
		fs::create_dir_all(&client).unwrap();
		ready_engagement(&client, "2026-12-02");
		fs::write(questionnaire_dir(&client).join(QUESTIONNAIRE_PDF), b"%PDF-1.4 questionnaire").unwrap();
		fs::write(questionnaire_dir(&client).join(QUESTIONNAIRE_ANSWERS), r#"{"review":[]}"#).unwrap();
		let lily = lily_with_documents(vec![("Will Template.docx", "Will - Client.docx")]);

		let plan = build_draft_plan(&client, &lily, &no_dropbox(), "drafts").unwrap();
		assert!(!plan.ready);
		assert!(plan.gate.contains(QUESTIONNAIRE_VALIDATION), "{}", plan.gate);
		assert!(plan.gate.contains("rebuild"), "{}", plan.gate);

		write_receipt(&client, true);
		let plan = build_draft_plan(&client, &lily, &no_dropbox(), "drafts").unwrap();
		assert!(plan.ready, "{}", plan.gate);
		let _ = fs::remove_dir_all(&root);
	}

	#[test]
	fn an_invalid_receipt_names_the_mismatch_and_holds_drafting() {
		let root = temp_root("receipt-invalid");
		let client = root.join("client");
		fs::create_dir_all(&client).unwrap();
		ready_engagement(&client, "2026-12-02");
		validated_questionnaire(&client);
		fs::write(
			questionnaire_dir(&client).join(QUESTIONNAIRE_VALIDATION),
			r#"{"ok":false,"status":"needs_review","mismatches":["a.client.first_name: expected \"Alice\", read \"Alicia\""],"answers_sha256":"","questionnaire_sha256":""}"#,
		)
		.unwrap();
		let lily = lily_with_documents(vec![("Will Template.docx", "Will - Client.docx")]);

		let plan = build_draft_plan(&client, &lily, &no_dropbox(), "drafts").unwrap();
		assert!(!plan.ready);
		assert!(plan.gate.contains("did not validate"), "{}", plan.gate);
		assert!(plan.gate.contains("expected \"Alice\""), "{}", plan.gate);
		let _ = fs::remove_dir_all(&root);
	}

	#[test]
	fn a_changed_answers_file_makes_the_receipt_stale() {
		let root = temp_root("receipt-answers");
		let client = root.join("client");
		fs::create_dir_all(&client).unwrap();
		ready_engagement(&client, "2026-12-02");
		validated_questionnaire(&client);
		let lily = lily_with_documents(vec![("Will Template.docx", "Will - Client.docx")]);

		fs::write(questionnaire_dir(&client).join(QUESTIONNAIRE_ANSWERS), r#"{"review":[],"values":{"a":1}}"#).unwrap();
		let plan = build_draft_plan(&client, &lily, &no_dropbox(), "drafts").unwrap();
		assert!(!plan.ready);
		assert!(
			plan.gate.contains("Questionnaire Answers.json changed"),
			"{}",
			plan.gate
		);
		let _ = fs::remove_dir_all(&root);
	}

	#[test]
	fn a_rebuilt_questionnaire_makes_the_receipt_stale() {
		let root = temp_root("receipt-pdf");
		let client = root.join("client");
		fs::create_dir_all(&client).unwrap();
		ready_engagement(&client, "2026-12-02");
		validated_questionnaire(&client);
		let lily = lily_with_documents(vec![("Will Template.docx", "Will - Client.docx")]);

		fs::write(questionnaire_dir(&client).join(QUESTIONNAIRE_PDF), b"%PDF-1.4 rebuilt").unwrap();
		let plan = build_draft_plan(&client, &lily, &no_dropbox(), "drafts").unwrap();
		assert!(!plan.ready);
		assert!(
			plan.gate.contains("Questionnaire.pdf changed"),
			"{}",
			plan.gate
		);
		let _ = fs::remove_dir_all(&root);
	}

	#[test]
	fn a_legacy_folder_without_answers_keeps_the_engagement_only_gate() {
		let root = temp_root("legacy-receipt");
		let client = root.join("client");
		fs::create_dir_all(&client).unwrap();
		ready_engagement(&client, "2026-12-02");
		fs::write(questionnaire_dir(&client).join(QUESTIONNAIRE_PDF), b"%PDF-1.4 legacy").unwrap();
		let lily = lily_with_documents(vec![("Will Template.docx", "Will - Client.docx")]);

		let plan = build_draft_plan(&client, &lily, &no_dropbox(), "drafts").unwrap();
		assert!(plan.ready, "{}", plan.gate);
		assert!(plan.gate.is_empty());
		let _ = fs::remove_dir_all(&root);
	}

	#[test]
	fn a_receipt_without_answers_holds_instead_of_passing_as_legacy() {
		let root = temp_root("receipt-no-answers");
		let client = root.join("client");
		fs::create_dir_all(&client).unwrap();
		ready_engagement(&client, "2026-12-02");
		fs::write(questionnaire_dir(&client).join(QUESTIONNAIRE_PDF), b"%PDF-1.4 questionnaire").unwrap();
		let lily = lily_with_documents(vec![("Will Template.docx", "Will - Client.docx")]);

		// Neither answers nor a receipt is the legacy shape, so it is ready.
		let plan = build_draft_plan(&client, &lily, &no_dropbox(), "drafts").unwrap();
		assert!(plan.ready, "{}", plan.gate);

		fs::write(
			questionnaire_dir(&client).join(QUESTIONNAIRE_VALIDATION),
			r#"{"ok":true,"page_count":13,"mismatches":[],"answers_sha256":null,"questionnaire_sha256":null}"#,
		)
		.unwrap();
		let plan = build_draft_plan(&client, &lily, &no_dropbox(), "drafts").unwrap();
		assert!(!plan.ready);
		assert!(
			plan.gate.contains("Questionnaire Answers.json is missing"),
			"{}",
			plan.gate
		);
		assert!(plan.gate.contains("rebuild"), "{}", plan.gate);

		fs::remove_file(questionnaire_dir(&client).join(QUESTIONNAIRE_VALIDATION)).unwrap();
		let plan = build_draft_plan(&client, &lily, &no_dropbox(), "drafts").unwrap();
		assert!(plan.ready, "{}", plan.gate);
		let _ = fs::remove_dir_all(&root);
	}

	#[test]
	fn a_filed_review_copy_is_reported_in_the_plan() {
		let root = temp_root("filed");
		let client = root.join("client");
		fs::create_dir_all(client.join(DRAFTS_DIR)).unwrap();
		ready_engagement(&client, "2026-12-02");
		fs::write(
			client
				.join(DRAFTS_DIR)
				.join("Will - Client (draft).docx"),
			b"filed",
		)
		.unwrap();
		let lily = lily_with_documents(vec![("Will Template.docx", "Will - Client.docx")]);

		let plan = build_draft_plan(&client, &lily, &no_dropbox(), "drafts").unwrap();
		assert!(plan.ready);
		assert!(plan.documents[0].review_filed);
		let _ = fs::remove_dir_all(&root);
	}

	#[cfg(unix)]
	#[test]
	fn a_drafted_document_is_filed_as_a_review_copy_with_notes_and_guidance() {
		let root = temp_root("draft");
		let client = root.join("client");
		let templates = root.join("templates");
		let repository = root.join("repo");
		fs::create_dir_all(&client).unwrap();
		fs::create_dir_all(&templates).unwrap();
		fs::write(questionnaire_dir(&client).join("Questionnaire.pdf"), b"%PDF-1.4").unwrap();
		fs::write(templates.join("Will Template.docx"), b"template").unwrap();
		ready_engagement(&client, "2026-12-02");
		write_fake_cli(
			&repository,
			r#"#!/usr/bin/env python3
import json, pathlib, sys
args = sys.argv[1:]
out = pathlib.Path(args[args.index('--output-dir') + 1])
guidance = pathlib.Path(args[args.index('--guidance') + 1])
out.mkdir(parents=True, exist_ok=True)
(out / 'review-copy.docx').write_bytes(b'review')
(out / 'summary.md').write_text('The will is complete.\n')
(out / 'flags.json').write_text(json.dumps([{"severity":"warning","message":"Confirm the guardian."}]))
(out / 'guidance.txt').write_bytes(guidance.read_bytes())
"#,
		);

		let progress = std::cell::RefCell::new(Vec::new());
		let outcomes = run_drafts_with(
			client.to_string_lossy().to_string(),
			templates.to_string_lossy().to_string(),
			vec![DraftRequest {
				template_rel_path: "Will Template.docx".to_string(),
				filename: "Will - Client.docx".to_string(),
			}],
			DraftSettings {
				agent_repo_dir: Some(repository.to_string_lossy().to_string()),
				..Default::default()
			},
			"drafts",
			&no_dropbox(),
			|update| progress.borrow_mut().push(update.state),
		)
		.unwrap();

		assert!(outcomes[0].ok && !outcomes[0].skipped);
		let filed = client
			.join(DRAFTS_DIR)
			.join("Will - Client (draft).docx");
		assert_eq!(b"review", fs::read(&filed).unwrap().as_slice());
		assert_eq!(vec!["running", "done"], progress.into_inner());

		let notes = fs::read_to_string(client.join(DRAFTS_DIR).join(REVIEW_NOTES)).unwrap();
		assert!(notes.contains("Will - Client"), "{}", notes);
		assert!(notes.contains("Status: Drafted"), "{}", notes);
		assert!(notes.contains("December 2, 2026"), "{}", notes);
		assert!(notes.contains("The will is complete."), "{}", notes);
		assert!(notes.contains("Confirm the guardian."), "{}", notes);
		assert!(notes.contains(&filed.to_string_lossy().to_string()), "{}", notes);

		let guidance = fs::read_to_string(
			repository
				.join(".tmp/app-drafts")
				.read_dir()
				.unwrap()
				.next()
				.unwrap()
				.unwrap()
				.path()
				.join("Signing Date.md"),
		)
		.unwrap();
		assert!(guidance.contains("2026-12-02"));
		assert!(guidance.contains("December 2, 2026"));
		let _ = fs::remove_dir_all(&root);
	}

	#[cfg(unix)]
	#[test]
	fn failed_rows_reach_the_review_notes() {
		let root = temp_root("failed");
		let client = root.join("client");
		let templates = root.join("templates");
		let repository = root.join("repo");
		fs::create_dir_all(&client).unwrap();
		fs::create_dir_all(&templates).unwrap();
		fs::write(questionnaire_dir(&client).join("Questionnaire.pdf"), b"%PDF-1.4").unwrap();
		ready_engagement(&client, "2026-12-02");
		write_fake_cli(&repository, "#!/bin/sh\nexit 0\n");

		let outcomes = run_drafts_with(
			client.to_string_lossy().to_string(),
			templates.to_string_lossy().to_string(),
			vec![DraftRequest {
				template_rel_path: "Missing Template.docx".to_string(),
				filename: "Will - Client.docx".to_string(),
			}],
			DraftSettings {
				agent_repo_dir: Some(repository.to_string_lossy().to_string()),
				..Default::default()
			},
			"drafts",
			&no_dropbox(),
			|_| {},
		)
		.unwrap();

		assert!(!outcomes[0].ok);
		let notes = fs::read_to_string(client.join(DRAFTS_DIR).join(REVIEW_NOTES)).unwrap();
		assert!(notes.contains("Status: Failed"), "{}", notes);
		assert!(notes.contains("Template not found"), "{}", notes);
		assert!(notes.contains("Missing Template.docx"), "{}", notes);
		let _ = fs::remove_dir_all(&root);
	}

	#[cfg(unix)]
	#[test]
	fn an_already_filed_review_copy_is_not_drafted_again() {
		let root = temp_root("already-filed");
		let client = root.join("client");
		let templates = root.join("templates");
		let repository = root.join("repo");
		fs::create_dir_all(client.join(DRAFTS_DIR)).unwrap();
		fs::create_dir_all(&templates).unwrap();
		fs::write(questionnaire_dir(&client).join("Questionnaire.pdf"), b"%PDF-1.4").unwrap();
		fs::write(templates.join("Will Template.docx"), b"template").unwrap();
		fs::write(
			client
				.join(DRAFTS_DIR)
				.join("Will - Client (draft).docx"),
			b"filed",
		)
		.unwrap();
		ready_engagement(&client, "2026-12-02");
		write_fake_cli(
			&repository,
			"#!/usr/bin/env python3\nimport pathlib, sys\npathlib.Path(sys.argv[sys.argv.index('--output-dir') + 1], 'review-copy.docx').write_bytes(b'regenerated')\n",
		);
		fs::write(
			client.join(DRAFTS_DIR).join(REVIEW_NOTES),
			b"Previous run notes\n",
		)
		.unwrap();

		let outcomes = run_drafts_with(
			client.to_string_lossy().to_string(),
			templates.to_string_lossy().to_string(),
			vec![DraftRequest {
				template_rel_path: "Will Template.docx".to_string(),
				filename: "Will - Client.docx".to_string(),
			}],
			DraftSettings {
				agent_repo_dir: Some(repository.to_string_lossy().to_string()),
				..Default::default()
			},
			"drafts",
			&no_dropbox(),
			|_| {},
		)
		.unwrap();

		assert!(outcomes[0].ok && outcomes[0].skipped);
		let filed = client
			.join(DRAFTS_DIR)
			.join("Will - Client (draft).docx");
		assert_eq!(b"filed", fs::read(&filed).unwrap().as_slice());
		let notes = fs::read_to_string(client.join(DRAFTS_DIR).join(REVIEW_NOTES)).unwrap();
		assert_eq!("Previous run notes\n", notes);
		let _ = fs::remove_dir_all(&root);
	}

	#[cfg(unix)]
	#[test]
	fn the_runner_refuses_a_gated_folder_even_when_called_directly() {
		let root = temp_root("runner-gate");
		let client = root.join("client");
		let templates = root.join("templates");
		let repository = root.join("repo");
		fs::create_dir_all(&client).unwrap();
		fs::create_dir_all(&templates).unwrap();
		fs::write(questionnaire_dir(&client).join("Questionnaire.pdf"), b"%PDF-1.4").unwrap();
		write_fake_cli(&repository, "#!/bin/sh\nexit 0\n");

		let error = run_drafts_with(
			client.to_string_lossy().to_string(),
			templates.to_string_lossy().to_string(),
			vec![DraftRequest {
				template_rel_path: "Will Template.docx".to_string(),
				filename: "Will - Client.docx".to_string(),
			}],
			DraftSettings {
				agent_repo_dir: Some(repository.to_string_lossy().to_string()),
				..Default::default()
			},
			"drafts",
			&no_dropbox(),
			|_| {},
		)
		.unwrap_err();

		assert!(error.contains("file gate"), "{}", error);
		assert!(!client.join(DRAFTS_DIR).join(REVIEW_NOTES).exists());
		let _ = fs::remove_dir_all(&root);
	}

	#[cfg(unix)]
	#[test]
	fn the_runner_refuses_a_dropbox_folder_that_is_not_up_to_date() {
		let root = temp_root("runner-dropbox");
		let client = root.join("client");
		let templates = root.join("templates");
		let repository = root.join("repo");
		fs::create_dir_all(&client).unwrap();
		fs::create_dir_all(&templates).unwrap();
		fs::write(questionnaire_dir(&client).join("Questionnaire.pdf"), b"%PDF-1.4").unwrap();
		write_fake_cli(&repository, "#!/bin/sh\nexit 0\n");
		let syncing = dropbox_policy(&root, "syncing", &client);

		let error = run_drafts_with(
			client.to_string_lossy().to_string(),
			templates.to_string_lossy().to_string(),
			vec![DraftRequest {
				template_rel_path: "Will Template.docx".to_string(),
				filename: "Will - Client.docx".to_string(),
			}],
			DraftSettings {
				agent_repo_dir: Some(repository.to_string_lossy().to_string()),
				..Default::default()
			},
			"drafts",
			&syncing,
			|_| {},
		)
		.unwrap_err();

		assert!(error.contains("file gate"), "{}", error);
		assert!(error.contains("Dropbox reports \"syncing\""), "{}", error);
		assert!(!client.join(DRAFTS_DIR).exists());
		let _ = fs::remove_dir_all(&root);
	}

	#[cfg(unix)]
	#[test]
	fn the_runner_refuses_a_stale_questionnaire_receipt() {
		let root = temp_root("runner-receipt");
		let client = root.join("client");
		let templates = root.join("templates");
		let repository = root.join("repo");
		fs::create_dir_all(&client).unwrap();
		fs::create_dir_all(&templates).unwrap();
		fs::write(questionnaire_dir(&client).join("Questionnaire.pdf"), b"%PDF-1.4").unwrap();
		fs::write(questionnaire_dir(&client).join(QUESTIONNAIRE_ANSWERS), r#"{"review":[]}"#).unwrap();
		write_fake_cli(&repository, "#!/bin/sh\nexit 0\n");

		let error = run_drafts_with(
			client.to_string_lossy().to_string(),
			templates.to_string_lossy().to_string(),
			vec![DraftRequest {
				template_rel_path: "Will Template.docx".to_string(),
				filename: "Will - Client.docx".to_string(),
			}],
			DraftSettings {
				agent_repo_dir: Some(repository.to_string_lossy().to_string()),
				..Default::default()
			},
			"drafts",
			&no_dropbox(),
			|_| {},
		)
		.unwrap_err();

		assert!(error.contains(QUESTIONNAIRE_VALIDATION), "{}", error);
		assert!(!client.join(DRAFTS_DIR).join(REVIEW_NOTES).exists());
		let _ = fs::remove_dir_all(&root);
	}

	#[test]
	fn preparation_planning_does_not_require_an_engagement_record() {
		let root = temp_root("prep-plan");
		let client = root.join("client");
		fs::create_dir_all(&client).unwrap();
		validated_questionnaire(&client);
		let mut lily = lily_with_documents(vec![(
			"Engagement Letter Template.docx",
			"Engagement Letter - Client.docx",
		)]);
		lily.required_documents[0].stage = DocumentStage::Preparation;

		let plan = build_draft_plan(&client, &lily, &no_dropbox(), "preparation").unwrap();
		assert!(plan.ready, "{}", plan.gate);
		assert!(plan.signing_date.is_empty());
		assert_eq!(1, plan.documents.len());
		assert_eq!("preparation", plan.documents[0].stage);
		assert!(!plan.documents[0].review_filed);

		let drafts = build_draft_plan(&client, &lily, &no_dropbox(), "drafts").unwrap();
		assert!(!drafts.ready);
		assert!(drafts.documents.is_empty());
		let _ = fs::remove_dir_all(&root);
	}

	#[cfg(unix)]
	#[test]
	fn a_preparation_draft_is_filed_clean_in_the_preparation_stage() {
		let root = temp_root("prep-draft");
		let client = root.join("client");
		let templates = root.join("templates");
		let repository = root.join("repo");
		fs::create_dir_all(&client).unwrap();
		fs::create_dir_all(&templates).unwrap();
		validated_questionnaire(&client);
		fs::write(
			templates.join("Engagement Letter Template.docx"),
			b"template",
		)
		.unwrap();
		write_fake_cli(
			&repository,
			r#"#!/usr/bin/env python3
import pathlib, sys
args = sys.argv[1:]
out = pathlib.Path(args[args.index('--output-dir') + 1])
guidance = pathlib.Path(args[args.index('--guidance') + 1])
out.mkdir(parents=True, exist_ok=True)
(out / 'candidate.docx').write_bytes(b'clean letter')
(out / 'review-copy.docx').write_bytes(b'tracked letter')
(out / 'summary.md').write_text('The letter is complete.\n')
(out / 'flags.json').write_text('[]')
(out / 'guidance.txt').write_bytes(guidance.read_bytes())
"#,
		);

		let outcomes = run_drafts_with(
			client.to_string_lossy().to_string(),
			templates.to_string_lossy().to_string(),
			vec![DraftRequest {
				template_rel_path: "Engagement Letter Template.docx".to_string(),
				filename: "Engagement Letter - Client.docx".to_string(),
			}],
			DraftSettings {
				agent_repo_dir: Some(repository.to_string_lossy().to_string()),
				..Default::default()
			},
			"preparation",
			&no_dropbox(),
			|_| {},
		)
		.unwrap();

		assert!(outcomes[0].ok, "{}", outcomes[0].message);
		let filed = client
			.join(PREPARATION_DIR)
			.join("Engagement Letter - Client (draft).docx");
		assert_eq!(b"clean letter", fs::read(&filed).unwrap().as_slice());
		assert!(!client
			.join(PREPARATION_DIR)
			.join("Engagement Letter - Client.docx")
			.exists());
		let notes = fs::read_to_string(client.join(PREPARATION_DIR).join(PREPARATION_NOTES)).unwrap();
		assert!(notes.contains("Status: Drafted"), "{}", notes);
		assert!(notes.contains("Letter date:"), "{}", notes);
		let guidance = fs::read_to_string(
			repository
				.join(".tmp/app-drafts")
				.read_dir()
				.unwrap()
				.next()
				.unwrap()
				.unwrap()
				.path()
				.join(LETTER_DATE_GUIDANCE),
		)
		.unwrap();
		assert!(guidance.contains("Use this date as the date the engagement letter is sent."));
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
