// SPDX-License-Identifier: AGPL-3.0-or-later
//! Put a client folder into the shape the rest of Lily expects.
//!
//! Everything here is a proposal first: `plan_folder_tidy` lists the moves and
//! renames, and `apply_folder_tidy` performs only what the caller approves.
//! No file is deleted, and a move whose destination exists is skipped.

use std::fs::{self, File};
use std::io::Read;
use std::path::{Path, PathBuf};

use serde::{Deserialize, Serialize};
use tauri::command;
use zip::ZipArchive;

const SOURCE_DIR: &str = "0 - Source Files";
const DRAFTS_DIR: &str = "1 - Drafts";
const SOURCE_STAGING_DIR: &str = "SOURCE";
const REVIEW_SUFFIX: &str = " (review)";
const KEEP_AT_ROOT: [&str; 2] = ["Questionnaire.pdf", "Conversion Report.md"];

/// Category folders inside the source directory, and the names they should have.
const CATEGORY_NAMES: [(&str, &[&str]); 2] = [
    (
        "Prior Documents",
        &["prior doc", "prior docs", "prior documents", "previous docs"],
    ),
    (
        "Correspondence and Notes",
        &[
            "correspondence and notes",
            "notes and correspondence",
        ],
    ),
];

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct TidyOperation {
    /// `create-folder`, `move`, `rename`, or `remove-empty-folder`.
    pub kind: String,
    pub from: String,
    pub to: String,
    pub reason: String,
}

#[derive(Debug, Serialize)]
pub struct TidyResult {
    pub kind: String,
    pub path: String,
    pub ok: bool,
    pub message: String,
}

fn display(path: &Path) -> String {
    path.to_string_lossy().to_string()
}

fn operation(kind: &str, from: &Path, to: &Path, reason: &str) -> TidyOperation {
    TidyOperation {
        kind: kind.to_string(),
        from: display(from),
        to: display(to),
        reason: reason.to_string(),
    }
}

/// The canonical category folder for a directory name, if it is a known variant.
fn canonical_category(name: &str) -> Option<&'static str> {
    let lowered = name.trim().to_lowercase();
    for (canonical, variants) in CATEGORY_NAMES {
        if variants.contains(&lowered.as_str()) {
            return Some(canonical);
        }
    }
    None
}

/// Whether a DOCX carries tracked revisions, which is what marks a review copy.
fn has_revisions(path: &Path) -> Result<bool, String> {
    let file = File::open(path).map_err(|error| format!("Failed to read {}: {}", path.display(), error))?;
    let mut archive =
        ZipArchive::new(file).map_err(|error| format!("Not a DOCX package: {}", error))?;
    let mut document = String::new();
    match archive.by_name("word/document.xml") {
        Ok(mut entry) => {
            entry
                .read_to_string(&mut document)
                .map_err(|error| format!("Failed to read word/document.xml: {}", error))?;
        }
        Err(_) => return Ok(false),
    }
    Ok(document.contains("<w:ins ") || document.contains("<w:del "))
}

/// The file name a draft should have, given whether it carries revisions.
fn review_name(filename: &str, has_revisions: bool) -> String {
    let stem = filename.strip_suffix(".docx").unwrap_or(filename);
    let base = stem.strip_suffix(REVIEW_SUFFIX).unwrap_or(stem);
    if has_revisions {
        format!("{base}{REVIEW_SUFFIX}.docx")
    } else {
        format!("{base}.docx")
    }
}

fn sorted_entries(directory: &Path) -> Result<Vec<fs::DirEntry>, String> {
    let mut entries: Vec<fs::DirEntry> = fs::read_dir(directory)
        .map_err(|error| format!("Failed to read {}: {}", directory.display(), error))?
        .collect::<Result<_, _>>()
        .map_err(|error| format!("Failed to read {}: {}", directory.display(), error))?;
    entries.sort_by_key(|entry| entry.file_name());
    Ok(entries)
}

fn is_hidden(name: &str) -> bool {
    name.starts_with('.')
}

fn plan_root(
    working_dir: &Path,
    source: &Path,
    operations: &mut Vec<TidyOperation>,
) -> Result<(), String> {
    for entry in sorted_entries(working_dir)? {
        let name = entry.file_name().to_string_lossy().to_string();
        if is_hidden(&name) || name == SOURCE_DIR || name == DRAFTS_DIR {
            continue;
        }
        if KEEP_AT_ROOT.contains(&name.as_str()) {
            continue;
        }
        let path = entry.path();
        if name == SOURCE_STAGING_DIR && path.is_dir() {
            for staged in sorted_entries(&path)? {
                let staged_name = staged.file_name().to_string_lossy().to_string();
                operations.push(operation(
                    "move",
                    &staged.path(),
                    &source.join(&staged_name),
                    "a staged SOURCE folder holds client material",
                ));
            }
            operations.push(operation(
                "remove-empty-folder",
                &path,
                &path,
                "the SOURCE staging folder leaves once its files have moved",
            ));
            continue;
        }
        operations.push(operation(
            "move",
            &path,
            &source.join(&name),
            "loose material belongs in the source folder",
        ));
    }
    Ok(())
}

fn plan_categories(source: &Path, operations: &mut Vec<TidyOperation>) -> Result<(), String> {
    if !source.is_dir() {
        return Ok(());
    }
    for entry in sorted_entries(source)? {
        if !entry.path().is_dir() {
            continue;
        }
        let name = entry.file_name().to_string_lossy().to_string();
        if is_hidden(&name) {
            continue;
        }
        if let Some(canonical) = canonical_category(&name) {
            if canonical != name {
                operations.push(operation(
                    "rename",
                    &entry.path(),
                    &source.join(canonical),
                    "the category folder has one standard name",
                ));
            }
        }
    }
    Ok(())
}

fn plan_draft_names(drafts: &Path, operations: &mut Vec<TidyOperation>) -> Result<(), String> {
    if !drafts.is_dir() {
        return Ok(());
    }
    for entry in sorted_entries(drafts)? {
        let path = entry.path();
        if !path.is_file() {
            continue;
        }
        let name = entry.file_name().to_string_lossy().to_string();
        if !name.to_lowercase().ends_with(".docx") || is_hidden(&name) {
            continue;
        }
        let revisions = has_revisions(&path)?;
        let wanted = review_name(&name, revisions);
        if wanted != name {
            operations.push(operation(
                "rename",
                &path,
                &drafts.join(&wanted),
                if revisions {
                    "a draft with tracked changes is a review copy"
                } else {
                    "a draft without tracked changes is not a review copy"
                },
            ));
        }
    }
    Ok(())
}

/// Propose the moves and renames that put this folder in shape.
#[command]
pub fn plan_folder_tidy(working_dir: String) -> Result<Vec<TidyOperation>, String> {
    let folder = PathBuf::from(&working_dir);
    if !folder.is_dir() {
        return Err(format!("Client folder not found: {}", working_dir));
    }
    let source = folder.join(SOURCE_DIR);
    let drafts = folder.join(DRAFTS_DIR);
    let mut operations = Vec::new();
    if !source.exists() {
        operations.push(operation(
            "create-folder",
            &source,
            &source,
            "every client folder keeps its material in a source folder",
        ));
    }
    if !drafts.exists() {
        operations.push(operation(
            "create-folder",
            &drafts,
            &drafts,
            "every client folder keeps its drafts in a drafts folder",
        ));
    }
    plan_root(&folder, &source, &mut operations)?;
    plan_categories(&source, &mut operations)?;
    plan_draft_names(&drafts, &mut operations)?;
    Ok(operations)
}

fn within(working_dir: &Path, path: &Path) -> bool {
    path.starts_with(working_dir)
}

/// Perform the approved operations, skipping anything that no longer applies.
#[command]
pub fn apply_folder_tidy(
    working_dir: String,
    operations: Vec<TidyOperation>,
) -> Result<Vec<TidyResult>, String> {
    let folder = PathBuf::from(&working_dir);
    if !folder.is_dir() {
        return Err(format!("Client folder not found: {}", working_dir));
    }
    let mut results = Vec::new();
    for item in operations {
        let from = PathBuf::from(&item.from);
        let to = PathBuf::from(&item.to);
        if !within(&folder, &from) || !within(&folder, &to) {
            results.push(TidyResult {
                kind: item.kind,
                path: display(&from),
                ok: false,
                message: "Refused: the path is outside the client folder".to_string(),
            });
            continue;
        }
        let outcome = match item.kind.as_str() {
            "create-folder" => fs::create_dir_all(&to).map(|_| ()),
            "move" | "rename" => {
                if !from.exists() {
                    results.push(TidyResult {
                        kind: item.kind,
                        path: display(&from),
                        ok: false,
                        message: "Skipped: the file is no longer there".to_string(),
                    });
                    continue;
                }
                if to.exists() {
                    results.push(TidyResult {
                        kind: item.kind,
                        path: display(&from),
                        ok: false,
                        message: format!("Skipped: {} already exists", display(&to)),
                    });
                    continue;
                }
                if let Some(parent) = to.parent() {
                    fs::create_dir_all(parent).map_err(|error| {
                        format!("Failed to create {}: {}", parent.display(), error)
                    })?;
                }
                fs::rename(&from, &to)
            }
            "remove-empty-folder" => {
                let empty = from.is_dir()
                    && fs::read_dir(&from)
                        .map(|mut entries| entries.next().is_none())
                        .unwrap_or(false);
                if empty {
                    fs::remove_dir(&from)
                } else {
                    results.push(TidyResult {
                        kind: item.kind,
                        path: display(&from),
                        ok: false,
                        message: "Skipped: the folder still holds files".to_string(),
                    });
                    continue;
                }
            }
            other => {
                results.push(TidyResult {
                    kind: other.to_string(),
                    path: display(&from),
                    ok: false,
                    message: "Skipped: unknown operation".to_string(),
                });
                continue;
            }
        };
        results.push(TidyResult {
            kind: item.kind,
            path: display(&from),
            ok: outcome.is_ok(),
            message: match outcome {
                Ok(()) => item.reason,
                Err(error) => error.to_string(),
            },
        });
    }
    Ok(results)
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::io::Write;
    use uuid::Uuid;

    fn temp_folder(label: &str) -> PathBuf {
        let directory = std::env::temp_dir().join(format!("lily-tidy-{}-{}", label, Uuid::new_v4()));
        fs::create_dir_all(&directory).unwrap();
        directory
    }

    fn write_docx(path: &Path, tracked: bool) {
        let file = File::create(path).unwrap();
        let mut archive = zip::ZipWriter::new(file);
        archive
            .start_file(
                "word/document.xml",
                zip::write::SimpleFileOptions::default(),
            )
            .unwrap();
        let body = if tracked {
            "<w:document><w:body><w:p><w:ins w:id=\"1\" w:author=\"Lily\" w:date=\"2026-12-01T00:00:00Z\"><w:r><w:t>Name</w:t></w:r></w:ins></w:p></w:body></w:document>"
        } else {
            "<w:document><w:body><w:p><w:r><w:t>Name</w:t></w:r></w:p></w:body></w:document>"
        };
        archive.write_all(body.as_bytes()).unwrap();
        archive.finish().unwrap();
    }

    #[test]
    fn a_loose_root_and_odd_category_names_are_proposed_for_moving() {
        let folder = temp_folder("structure");
        fs::write(folder.join("Questionnaire.pdf"), b"%PDF").unwrap();
        fs::write(folder.join("notes.txt"), b"note").unwrap();
        fs::create_dir_all(folder.join(SOURCE_DIR).join("Prior Docs")).unwrap();
        fs::create_dir_all(folder.join(SOURCE_DIR).join("Notes and Correspondence")).unwrap();

        let operations = plan_folder_tidy(display(&folder)).unwrap();
        let kinds: Vec<(&str, &str)> = operations
            .iter()
            .map(|operation| {
                (
                    operation.kind.as_str(),
                    Path::new(&operation.to)
                        .file_name()
                        .unwrap()
                        .to_str()
                        .unwrap(),
                )
            })
            .collect();

        assert!(kinds.contains(&("create-folder", DRAFTS_DIR)));
        assert!(kinds.contains(&("move", "notes.txt")));
        assert!(!kinds.iter().any(|(_, name)| *name == "Questionnaire.pdf"));
        assert!(kinds.contains(&("rename", "Prior Documents")));
        assert!(kinds.contains(&("rename", "Correspondence and Notes")));
        let _ = fs::remove_dir_all(&folder);
    }

    #[test]
    fn applying_the_plan_moves_and_renames_without_losing_files() {
        let folder = temp_folder("apply");
        fs::write(folder.join("Questionnaire.pdf"), b"%PDF").unwrap();
        fs::write(folder.join("loose.txt"), b"note").unwrap();
        fs::create_dir_all(folder.join(SOURCE_DIR).join("Prior Docs")).unwrap();
        fs::write(folder.join(SOURCE_DIR).join("Prior Docs").join("old.pdf"), b"old").unwrap();
        fs::create_dir_all(folder.join(DRAFTS_DIR)).unwrap();
        write_docx(&folder.join(DRAFTS_DIR).join("Will - Client.docx"), true);
        write_docx(&folder.join(DRAFTS_DIR).join("GPOA - Client (review).docx"), false);

        let operations = plan_folder_tidy(display(&folder)).unwrap();
        let results = apply_folder_tidy(display(&folder), operations).unwrap();
        assert!(results.iter().all(|result| result.ok), "{:?}", results);

        assert!(folder.join(SOURCE_DIR).join("loose.txt").is_file());
        assert!(folder.join(SOURCE_DIR).join("Prior Documents").join("old.pdf").is_file());
        assert!(!folder.join(SOURCE_DIR).join("Prior Docs").exists());
        assert!(folder.join(DRAFTS_DIR).join("Will - Client (review).docx").is_file());
        assert!(folder.join(DRAFTS_DIR).join("GPOA - Client.docx").is_file());
        let _ = fs::remove_dir_all(&folder);
    }

    #[test]
    fn review_names_follow_the_tracked_changes() {
        assert_eq!("Will (review).docx", review_name("Will.docx", true));
        assert_eq!("Will.docx", review_name("Will.docx", false));
        assert_eq!("Will (review).docx", review_name("Will (review).docx", true));
        assert_eq!("Will.docx", review_name("Will (review).docx", false));
    }

    #[test]
    fn a_staged_source_folder_is_emptied_into_the_source_directory() {
        let folder = temp_folder("staged");
        fs::create_dir_all(folder.join(SOURCE_STAGING_DIR)).unwrap();
        fs::write(folder.join(SOURCE_STAGING_DIR).join("scan.pdf"), b"scan").unwrap();

        let operations = plan_folder_tidy(display(&folder)).unwrap();
        assert!(operations.iter().any(|operation| {
            operation.kind == "move" && operation.from.ends_with("scan.pdf")
        }));
        let results = apply_folder_tidy(display(&folder), operations).unwrap();
        assert!(results.iter().all(|result| result.ok), "{:?}", results);
        assert!(folder.join(SOURCE_DIR).join("scan.pdf").is_file());
        assert!(!folder.join(SOURCE_STAGING_DIR).exists());
        let _ = fs::remove_dir_all(&folder);
    }
}
