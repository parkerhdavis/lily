// SPDX-License-Identifier: AGPL-3.0-or-later
//! Turn an old questionnaire into the current Estate Planning Questionnaire.
//!
//! The deterministic work belongs to the questionnaire project's converter, so
//! this module only runs its commands in order and reports what they said. A
//! source whose questionnaire is scanned or plain text cannot be mapped
//! automatically; the app reports that rather than guessing field values.

use std::fs;
use std::path::{Path, PathBuf};
use std::process::Command;

use serde::Serialize;
use serde_json::Value;
use tauri::command;
use uuid::Uuid;

const QUESTIONNAIRE_PROJECT: &str = "00 - Questionnaire";
const CONVERTER: &str = "scripts/convert.ts";
const CURRENT_FORM: &str = "Estate Planning Questionnaire.pdf";
const OUTPUT_PDF: &str = "Questionnaire.pdf";
const OUTPUT_REPORT: &str = "Conversion Report.md";

#[derive(Debug, Serialize)]
pub struct ConversionOutcome {
    /// `converted`, or `needs_transcription` when the form cannot be read.
    pub status: String,
    pub questionnaire: Option<String>,
    pub kind: Option<String>,
    pub report: Option<String>,
    pub page_count: u64,
    pub ok: bool,
    pub review: Vec<String>,
    pub mismatches: Vec<String>,
    pub message: String,
}

fn bun_binary() -> PathBuf {
    if let Ok(path) = std::env::var("LILY_BUN") {
        if !path.trim().is_empty() {
            return PathBuf::from(path);
        }
    }
    if let Some(home) = dirs::home_dir() {
        let candidate = home.join(".bun").join("bin").join("bun");
        if candidate.is_file() {
            return candidate;
        }
    }
    PathBuf::from("bun")
}

fn run_converter(project: &Path, arguments: &[&str]) -> Result<Value, String> {
    let output = Command::new(bun_binary())
        .arg("run")
        .arg(CONVERTER)
        .args(arguments)
        .current_dir(project)
        .output()
        .map_err(|error| format!("Failed to start the questionnaire converter: {}", error))?;
    if !output.status.success() {
        let stderr = String::from_utf8_lossy(&output.stderr);
        let stdout = String::from_utf8_lossy(&output.stdout);
        return Err(format!(
            "The questionnaire converter failed: {}{}",
            stderr.trim(),
            if stdout.trim().is_empty() {
                String::new()
            } else {
                format!("\n{}", stdout.trim())
            }
        ));
    }
    let text = String::from_utf8_lossy(&output.stdout);
    serde_json::from_str(text.trim())
        .map_err(|error| format!("The questionnaire converter printed unreadable output: {}", error))
}

fn inspect_source(project: &Path, folder: &Path) -> Result<Value, String> {
    run_converter(
        project,
        &["inspect", "--source", &folder.to_string_lossy(), "--json"],
    )
}

fn file_entry<'a>(inspection: &'a Value, path: &str) -> Option<&'a Value> {
    inspection
        .get("files")
        .and_then(Value::as_array)
        .and_then(|files| {
            files
                .iter()
                .find(|file| file.get("path").and_then(Value::as_str) == Some(path))
        })
}

fn review_notes(answers: &Value) -> Vec<String> {
    answers
        .get("review")
        .and_then(Value::as_array)
        .map(|items| {
            items
                .iter()
                .filter_map(|item| {
                    let note = item.get("note").and_then(Value::as_str)?;
                    let field = item.get("field").and_then(Value::as_str);
                    Some(match field {
                        Some(field) => format!("{}: {}", field, note),
                        None => note.to_string(),
                    })
                })
                .collect()
        })
        .unwrap_or_default()
}

/// Convert this folder's old questionnaire into the current one.
#[command]
pub fn convert_client_questionnaire(
    working_dir: String,
    templates_dir: String,
) -> Result<ConversionOutcome, String> {
    let folder = PathBuf::from(&working_dir);
    if !folder.is_dir() {
        return Err(format!("Client folder not found: {}", working_dir));
    }
    let project = PathBuf::from(&templates_dir).join(QUESTIONNAIRE_PROJECT);
    if !project.join(CONVERTER).is_file() {
        return Err(format!(
            "The questionnaire project is missing its converter: {}",
            project.join(CONVERTER).display()
        ));
    }
    let form = project.join(CURRENT_FORM);
    if !form.is_file() {
        return Err(format!(
            "The current questionnaire is missing: {}",
            form.display()
        ));
    }
    let output_pdf = folder.join(OUTPUT_PDF);
    if output_pdf.exists() {
        return Err(format!(
            "{} already holds a Questionnaire.pdf",
            folder.display()
        ));
    }

    let inspection = inspect_source(&project, &folder)?;
    let recommended = inspection
        .get("recommended")
        .and_then(Value::as_str)
        .ok_or_else(|| {
            "No questionnaire was found in this folder; put the old form in it first".to_string()
        })?;
    let source_pdf = PathBuf::from(recommended);
    if source_pdf == output_pdf {
        return Err("The folder already holds a Questionnaire.pdf".to_string());
    }
    let kind = file_entry(&inspection, recommended)
        .and_then(|file| file.get("kind"))
        .and_then(Value::as_str)
        .unwrap_or("unknown")
        .to_string();
    if kind != "fillable" {
        return Ok(ConversionOutcome {
            status: "needs_transcription".to_string(),
            questionnaire: Some(recommended.to_string()),
            kind: Some(kind.clone()),
            report: None,
            page_count: 0,
            ok: false,
            review: Vec::new(),
            mismatches: Vec::new(),
            message: format!(
                "The questionnaire is {} and has to be read page by page; automatic conversion needs a fillable form.",
                kind
            ),
        });
    }

    let working = project.join(".working").join(format!("convert-{}", Uuid::new_v4()));
    fs::create_dir_all(&working)
        .map_err(|error| format!("Failed to create {}: {}", working.display(), error))?;
    let fields = working.join("fields.json");
    let answers = working.join("answers.json");

    run_converter(
        &project,
        &["read", "--pdf", recommended, "--out", &fields.to_string_lossy()],
    )?;
    run_converter(
        &project,
        &[
            "map-legacy",
            "--fields",
            &fields.to_string_lossy(),
            "--out",
            &answers.to_string_lossy(),
            "--source",
            &folder.to_string_lossy(),
            "--questionnaire",
            &form.to_string_lossy(),
        ],
    )?;
    run_converter(
        &project,
        &[
            "build",
            "--answers",
            &answers.to_string_lossy(),
            "--out",
            &output_pdf.to_string_lossy(),
        ],
    )?;
    let validation = run_converter(
        &project,
        &[
            "validate",
            "--answers",
            &answers.to_string_lossy(),
            "--pdf",
            &output_pdf.to_string_lossy(),
        ],
    )?;
    let report = folder.join(OUTPUT_REPORT);
    run_converter(
        &project,
        &[
            "report",
            "--answers",
            &answers.to_string_lossy(),
            "--out",
            &report.to_string_lossy(),
            "--pdf",
            &output_pdf.to_string_lossy(),
        ],
    )?;

    let answers_json: Value = fs::read_to_string(&answers)
        .ok()
        .and_then(|text| serde_json::from_str(&text).ok())
        .unwrap_or(Value::Null);
    let review = review_notes(&answers_json);
    let mismatches: Vec<String> = validation
        .get("mismatches")
        .and_then(Value::as_array)
        .map(|items| {
            items
                .iter()
                .filter_map(|item| item.get("note").and_then(Value::as_str))
                .map(str::to_string)
                .collect()
        })
        .unwrap_or_default();
    let page_count = validation
        .get("page_count")
        .and_then(Value::as_u64)
        .unwrap_or(0);
    let ok = validation.get("ok").and_then(Value::as_bool).unwrap_or(false);
    let message = if ok {
        format!(
            "Built a {} page questionnaire with {} review item(s).",
            page_count,
            review.len()
        )
    } else {
        format!(
            "The questionnaire was built but did not validate: {} mismatch(es).",
            mismatches.len()
        )
    };
    Ok(ConversionOutcome {
        status: "converted".to_string(),
        questionnaire: Some(recommended.to_string()),
        kind: Some(kind),
        report: Some(report.to_string_lossy().to_string()),
        page_count,
        ok,
        review,
        mismatches,
        message,
    })
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn review_items_become_readable_lines() {
        let answers: Value = serde_json::from_str(
            r#"{"review":[{"field":"household.trust_name","note":"Confirm whether the plan includes a trust."},{"note":"A co-trustee election the form cannot express."}]}"#,
        )
        .unwrap();
        let notes = review_notes(&answers);
        assert_eq!(
            vec![
                "household.trust_name: Confirm whether the plan includes a trust.".to_string(),
                "A co-trustee election the form cannot express.".to_string(),
            ],
            notes
        );
    }

    #[test]
    fn a_missing_review_list_is_empty() {
        let answers: Value = serde_json::from_str(r#"{"values":{}}"#).unwrap();
        assert!(review_notes(&answers).is_empty());
    }
}
