// SPDX-License-Identifier: AGPL-3.0-or-later
//! Headless questionnaire importer CLI.
//!
//! Usage:
//!   lily-render --questionnaire <Questionnaire.pdf> [--json]

// The binary pulls in the app's client-record modules but uses only the
// questionnaire importer.
#![allow(dead_code)]

#[path = "../client_folders.rs"]
mod client_folders;

#[path = "../client_names.rs"]
mod client_names;

#[path = "../lily_file.rs"]
mod lily_file;


#[path = "../pdf_questionnaire.rs"]
mod pdf_questionnaire;

#[path = "../provenance.rs"]
mod provenance;

use std::path::{Path, PathBuf};
use std::process::ExitCode;

fn usage() -> &'static str {
    "Usage:\n  lily-render --questionnaire <Questionnaire.pdf> [--json]"
}

fn parse_args() -> Result<PathBuf, String> {
    let arguments: Vec<String> = std::env::args().skip(1).collect();
    let mut questionnaire = None;
    let mut index = 0;
    while index < arguments.len() {
        match arguments[index].as_str() {
            "--questionnaire" => {
                let value = arguments
                    .get(index + 1)
                    .cloned()
                    .ok_or_else(|| "--questionnaire needs a value".to_string())?;
                questionnaire = Some(PathBuf::from(value));
                index += 2;
            }
            "--json" => {
                index += 1;
            }
            "--help" | "-h" => return Err(usage().to_string()),
            other => return Err(format!("Unknown argument: {}\n{}", other, usage())),
        }
    }
    questionnaire.ok_or_else(|| usage().to_string())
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
    println!(
        "{}",
        serde_json::to_string_pretty(&lily).unwrap_or_default()
    );
    Ok(())
}

fn main() -> ExitCode {
    let path = match parse_args() {
        Ok(path) => path,
        Err(message) => {
            eprintln!("{}", message);
            return ExitCode::from(2);
        }
    };
    match import_questionnaire(&path) {
        Ok(()) => ExitCode::SUCCESS,
        Err(message) => {
            eprintln!("lily-render: {}", message);
            ExitCode::FAILURE
        }
    }
}
