// SPDX-License-Identifier: AGPL-3.0-or-later
//! Headless plan renderer and questionnaire importer CLI.
//!
//! Usage:
//!   lily-render --plan <plan.json> --client-dir <dir> --skeleton <docx> \
//!       --output <docx> [--spec <spec.json>] [--json]
//!   lily-render --plan <plan.json> --client-dir <dir> --spec <spec.json> \
//!       --validate-spec [--json]
//!   lily-render --questionnaire <Questionnaire.pdf> [--json]

// The binary pulls in the app's modules but exercises only the renderer and
// the questionnaire importer.
#![allow(dead_code)]

#[path = "../docx_ops.rs"]
mod docx_ops;

#[path = "../draft_spec.rs"]
mod draft_spec;

#[path = "../history.rs"]
mod history;

#[path = "../lily_file.rs"]
mod lily_file;

#[path = "../migrations.rs"]
mod migrations;

#[path = "../pdf_questionnaire.rs"]
mod pdf_questionnaire;

#[path = "../plan.rs"]
mod plan;

#[path = "../provenance.rs"]
mod provenance;

use std::fs;
use std::path::{Path, PathBuf};
use std::process::ExitCode;

struct Args {
	questionnaire: Option<PathBuf>,
	plan: Option<PathBuf>,
	client_dir: Option<PathBuf>,
	skeleton: Option<PathBuf>,
	output: Option<PathBuf>,
	spec: Option<PathBuf>,
	validate_spec: bool,
	json: bool,
}

fn usage() -> &'static str {
	"Usage:\n  lily-render --plan <plan.json> --client-dir <dir> --skeleton <docx> \
	 --output <docx> [--spec <spec.json>] [--json]\n  \
	 lily-render --plan <plan.json> --client-dir <dir> --spec <spec.json> \
	 --validate-spec [--json]\n  \
	 lily-render --questionnaire <Questionnaire.pdf> [--json]"
}

fn parse_args() -> Result<Args, String> {
	let arguments: Vec<String> = std::env::args().skip(1).collect();
	let mut questionnaire = None;
	let mut plan = None;
	let mut client_dir = None;
	let mut skeleton = None;
	let mut output = None;
	let mut spec = None;
	let mut validate_spec = false;
	let mut json = false;

	let mut index = 0;
	while index < arguments.len() {
		let flag = arguments[index].as_str();
		match flag {
			"--questionnaire" | "--plan" | "--client-dir" | "--skeleton" | "--output" | "--spec" => {
				let value = arguments
					.get(index + 1)
					.cloned()
					.ok_or_else(|| format!("{} needs a value", flag))?;
				match flag {
					"--questionnaire" => questionnaire = Some(PathBuf::from(value)),
					"--plan" => plan = Some(PathBuf::from(value)),
					"--client-dir" => client_dir = Some(PathBuf::from(value)),
					"--skeleton" => skeleton = Some(PathBuf::from(value)),
					"--output" => output = Some(PathBuf::from(value)),
					"--spec" => spec = Some(PathBuf::from(value)),
					_ => unreachable!(),
				}
				index += 2;
			}
			"--validate-spec" => {
				validate_spec = true;
				index += 1;
			}
			"--json" => {
				json = true;
				index += 1;
			}
			"--help" | "-h" => return Err(usage().to_string()),
			other => return Err(format!("Unknown argument: {}\n{}", other, usage())),
		}
	}

	if questionnaire.is_some() {
		let rendering = plan.is_some()
			|| client_dir.is_some()
			|| skeleton.is_some()
			|| output.is_some()
			|| spec.is_some()
			|| validate_spec;
		if rendering {
			return Err(format!(
				"--questionnaire cannot be combined with the rendering options\n{}",
				usage()
			));
		}
	} else if plan.is_none() || client_dir.is_none() {
		return Err(usage().to_string());
	}

	Ok(Args {
		questionnaire,
		plan,
		client_dir,
		skeleton,
		output,
		spec,
		validate_spec,
		json,
	})
}

fn load_view(client_dir: &Path) -> Result<plan::DataView, String> {
	lily_file::resolve_contact_variables(client_dir.to_string_lossy().to_string())?;
	let lily = lily_file::read_lily_file(&client_dir.to_string_lossy())?;
	Ok(plan::DataView::from_lily(&lily))
}

fn load_spec(path: &Path) -> Result<draft_spec::DraftSpec, String> {
	let text = fs::read_to_string(path)
		.map_err(|error| format!("Failed to read {}: {}", path.display(), error))?;
	serde_json::from_str(&text)
		.map_err(|error| format!("Failed to parse {}: {}", path.display(), error))
}

fn print_validation(validation: &draft_spec::DraftSpecValidation) {
	for issue in &validation.errors {
		eprintln!("error: {}", issue.message);
	}
	for issue in &validation.warnings {
		eprintln!("warning: {}", issue.message);
	}
}

fn print_json<T: serde::Serialize>(value: &T) {
	println!(
		"{}",
		serde_json::to_string_pretty(value).unwrap_or_default()
	);
}

/// Import a filled questionnaire PDF and print the client record as JSON.
fn import_questionnaire(path: &Path) -> Result<(), String> {
	let preview = pdf_questionnaire::preview_questionnaire(path)?;
	let filename = path
		.file_name()
		.filter(|name| !name.is_empty())
		.map(|name| name.to_string_lossy().to_string())
		.ok_or_else(|| format!("{} has no filename", path.display()))?;
	let lily = pdf_questionnaire::build_client_lily(&preview, &filename);
	print_json(&lily);
	Ok(())
}

fn print_report(report: &plan::RenderReport, json: bool) {
	if json {
		print_json(report);
	} else {
		println!(
			"Rendered {} ({} blocks)",
			report.output, report.blocks_rendered
		);
		for warning in &report.warnings {
			eprintln!("warning: {}", warning);
		}
	}
}

struct Stage {
	root: PathBuf,
}

impl Drop for Stage {
	fn drop(&mut self) {
		let _ = fs::remove_dir_all(&self.root);
	}
}

/// Write the composer's variables and bindings into a temporary client so the
/// CLI validates and renders exactly what the app's agent path would.
fn stage_client(
	client_dir: &Path,
	spec: &draft_spec::DraftSpec,
) -> Result<(Stage, PathBuf), String> {
	let unique = std::time::SystemTime::now()
		.duration_since(std::time::UNIX_EPOCH)
		.map(|duration| duration.as_nanos())
		.unwrap_or(0);
	let root = std::env::temp_dir().join(format!(
		"lily-spec-render-{}-{}",
		std::process::id(),
		unique
	));
	let client = root.join("client");
	fs::create_dir_all(&client)
		.map_err(|error| format!("Failed to create a staging client: {}", error))?;
	let current = lily_file::read_lily_file(&client_dir.to_string_lossy())?;
	let merged = draft_spec::build_client_from_spec(&current, spec);
	let text = serde_json::to_string_pretty(&merged)
		.map_err(|error| format!("Failed to serialise the staging client: {}", error))?;
	fs::write(client.join("Client.lily"), text)
		.map_err(|error| format!("Failed to write the staging client: {}", error))?;
	lily_file::resolve_contact_variables(client.to_string_lossy().to_string())?;
	Ok((Stage { root }, client))
}

fn execute(args: Args) -> Result<(), String> {
	if let Some(path) = &args.questionnaire {
		return import_questionnaire(path);
	}
	let plan_path = args.plan.as_deref().ok_or_else(usage)?;
	let client_dir = args.client_dir.as_deref().ok_or_else(usage)?;
	let plan = plan::read_plan_file(plan_path)?;
	let spec = match &args.spec {
		Some(path) => Some(load_spec(path)?),
		None => None,
	};
	let staged = match &spec {
		Some(spec) => Some(stage_client(client_dir, spec)?),
		None => None,
	};
	let effective_client = staged
		.as_ref()
		.map(|(_, client)| client.as_path())
		.unwrap_or(client_dir);
	let view = load_view(effective_client)?;

	if args.validate_spec {
		let spec = spec
			.as_ref()
			.ok_or_else(|| "--validate-spec needs --spec".to_string())?;
		let validation = draft_spec::validate_draft_spec(&plan, spec, &view);
		if args.json {
			print_json(&validation);
		} else {
			print_validation(&validation);
		}
		if validation.is_valid() {
			return Ok(());
		}
		return Err("the specification did not validate".to_string());
	}

	let skeleton = args
		.skeleton
		.as_ref()
		.ok_or_else(|| "--skeleton is required when rendering".to_string())?;
	let output = args
		.output
		.as_ref()
		.ok_or_else(|| "--output is required when rendering".to_string())?;

	if let Some(spec) = &spec {
		let validation = draft_spec::validate_draft_spec(&plan, spec, &view);
		if !validation.is_valid() {
			if args.json {
				print_json(&validation);
			} else {
				print_validation(&validation);
			}
			return Err("the specification did not validate".to_string());
		}
		let applied = draft_spec::apply_draft_spec(&plan, spec)?;
		let report = plan::render_plan_struct(&applied, effective_client, skeleton, output, None)?;
		print_report(&report, args.json);
	} else {
		let report = plan::render_plan(plan_path, effective_client, skeleton, output, None)?;
		print_report(&report, args.json);
	}

	Ok(())
}

fn main() -> ExitCode {
	let args = match parse_args() {
		Ok(args) => args,
		Err(message) => {
			eprintln!("{}", message);
			return ExitCode::from(2);
		}
	};

	match execute(args) {
		Ok(()) => ExitCode::SUCCESS,
		Err(message) => {
			eprintln!("lily-render: {}", message);
			ExitCode::FAILURE
		}
	}
}
