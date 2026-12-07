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

use crate::client_folders::{
    is_root_file, is_stage_name, DRAFTS_DIR, ENGAGEMENT_DIR, FINALS_DIR,
    LEGACY_CANONICAL_DRAFTS_DIR, LEGACY_DRAFTS_DIR, LEGACY_ENGAGEMENT_DIR, LEGACY_EXECUTED_DIR,
    LEGACY_INFORMATION_DIR, LEGACY_QUESTIONNAIRE_DIR, LEGACY_SETUP_DIR, LEGACY_SIGNED_DIR,
    LEGACY_SIGNINGS_DIR, LEGACY_SOURCE_DIR, PREPARATION_DIR, QUESTIONNAIRE_FILES, REVIEW_SUFFIX,
    SIGNED_DIR, SOURCE_DIR, STAGE_DIRS,
};
use crate::sync::SyncPolicy;

const SOURCE_STAGING_DIR: &str = "SOURCE";

/// Category folders inside the source directory, and the names they should have.
const CATEGORY_NAMES: [(&str, &[&str]); 2] = [
    (
        "Prior Documents",
        &[
            "prior doc",
            "prior docs",
            "prior documents",
            "previous docs",
        ],
    ),
    (
        "Correspondence and Notes",
        &["correspondence and notes", "notes and correspondence"],
    ),
];

/// One old stage folder and the stage it becomes.
struct StageMigration {
    legacy: &'static str,
    canonical: &'static str,
    rename_reason: &'static str,
    merge_reason: &'static str,
}

/// Highest slot first, so a rename never lands on a folder that is itself
/// waiting to move. A later legacy whose destination an earlier rename will
/// create is merged into that folder instead of renamed over it.
const STAGE_MIGRATIONS: [StageMigration; 10] = [
    StageMigration {
        legacy: LEGACY_SIGNINGS_DIR,
        canonical: SIGNED_DIR,
        rename_reason: "the old signings folder is the signing stage",
        merge_reason: "an earlier migration left signed documents in the old signings folder",
    },
    StageMigration {
        legacy: LEGACY_SIGNED_DIR,
        canonical: SIGNED_DIR,
        rename_reason: "the old signed folder is the signing stage",
        merge_reason: "an earlier migration left signed documents in the old signed folder",
    },
    StageMigration {
        legacy: LEGACY_EXECUTED_DIR,
        canonical: SIGNED_DIR,
        rename_reason: "the executed documents folder is the signing stage",
        merge_reason: "an earlier migration left documents in the old executed folder",
    },
    StageMigration {
        legacy: LEGACY_CANONICAL_DRAFTS_DIR,
        canonical: DRAFTS_DIR,
        rename_reason: "the old drafts folder is the drafts stage",
        merge_reason: "an earlier migration left drafts in the old drafts folder",
    },
    StageMigration {
        legacy: LEGACY_DRAFTS_DIR,
        canonical: DRAFTS_DIR,
        rename_reason: "an earlier drafts folder is the drafts stage",
        merge_reason: "an earlier migration left drafts in an older drafts folder",
    },
    StageMigration {
        legacy: LEGACY_QUESTIONNAIRE_DIR,
        canonical: PREPARATION_DIR,
        rename_reason: "the old questionnaire folder is the preparation stage",
        merge_reason: "an earlier migration left questionnaire files in the old questionnaire folder",
    },
    StageMigration {
        legacy: LEGACY_ENGAGEMENT_DIR,
        canonical: ENGAGEMENT_DIR,
        rename_reason: "the old engagement folder is the engagement stage",
        merge_reason: "an earlier migration left engagement files in the old engagement folder",
    },
    StageMigration {
        legacy: LEGACY_SETUP_DIR,
        canonical: SOURCE_DIR,
        rename_reason: "the old setup folder is the source stage",
        merge_reason: "an earlier migration left client material in the old setup folder",
    },
    StageMigration {
        legacy: LEGACY_INFORMATION_DIR,
        canonical: SOURCE_DIR,
        rename_reason: "the old information folder is the source stage",
        merge_reason: "an earlier migration left client material in the old information folder",
    },
    StageMigration {
        legacy: LEGACY_SOURCE_DIR,
        canonical: SOURCE_DIR,
        rename_reason: "the old source folder is the source stage",
        merge_reason: "an earlier migration left client material in the old source folder",
    },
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
pub(crate) fn has_revisions(path: &Path) -> Result<bool, String> {
    let file = File::open(path)
        .map_err(|error| format!("Failed to read {}: {}", path.display(), error))?;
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

/// Rename each old stage folder to its stage name, or empty it into a stage
/// folder an earlier run already created. Renames run before the missing
/// stage folders are created, so no create ever stands in a rename's way.
fn plan_stage_migrations(
    folder: &Path,
    operations: &mut Vec<TidyOperation>,
) -> Result<Vec<&'static str>, String> {
    let mut scheduled = Vec::new();
    for migration in STAGE_MIGRATIONS {
        let legacy = folder.join(migration.legacy);
        if !legacy.is_dir() {
            continue;
        }
        let canonical = folder.join(migration.canonical);
        let will_exist = canonical.exists() || scheduled.contains(&migration.canonical);
        if !will_exist {
            operations.push(operation(
                "rename",
                &legacy,
                &canonical,
                migration.rename_reason,
            ));
            scheduled.push(migration.canonical);
            continue;
        }
        for entry in sorted_entries(&legacy)? {
            let name = entry.file_name().to_string_lossy().to_string();
            operations.push(operation(
                "move",
                &entry.path(),
                &canonical.join(&name),
                migration.merge_reason,
            ));
        }
        operations.push(operation(
            "remove-empty-folder",
            &legacy,
            &legacy,
            "the old stage folder leaves once its files have moved",
        ));
        if !scheduled.contains(&migration.canonical) {
            scheduled.push(migration.canonical);
        }
    }
    Ok(scheduled)
}

fn plan_root(
    working_dir: &Path,
    source: &Path,
    operations: &mut Vec<TidyOperation>,
) -> Result<(), String> {
    for entry in sorted_entries(working_dir)? {
        let name = entry.file_name().to_string_lossy().to_string();
        if is_hidden(&name) || is_stage_name(&name) {
            continue;
        }
        if is_root_file(&name) {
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
            "loose material belongs in the source stage",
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

/// Move the questionnaire working files from the client root into preparation.
fn plan_questionnaire_files(
    folder: &Path,
    preparation: &Path,
    operations: &mut Vec<TidyOperation>,
) {
    for name in QUESTIONNAIRE_FILES {
        let from = folder.join(name);
        if !from.is_file() {
            continue;
        }
        operations.push(operation(
            "move",
            &from,
            &preparation.join(name),
            "the preparation step owns the current form and its answers",
        ));
    }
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
    let preparation = folder.join(PREPARATION_DIR);
    let drafts = folder.join(DRAFTS_DIR);
    let mut operations = Vec::new();
    let migrated = plan_stage_migrations(&folder, &mut operations)?;
    for stage in STAGE_DIRS {
        let path = folder.join(stage);
        if path.exists() || migrated.contains(&stage) {
            continue;
        }
        operations.push(operation(
            "create-folder",
            &path,
            &path,
            match stage {
                SOURCE_DIR => "every client folder holds a source stage",
                PREPARATION_DIR => "every client folder holds a preparation stage",
                ENGAGEMENT_DIR => "every client folder holds an engagement stage",
                DRAFTS_DIR => "every client folder holds a drafts stage",
                FINALS_DIR => "every client folder holds a finals stage",
                _ => "every client folder holds a signing stage",
            },
        ));
    }
    plan_questionnaire_files(&folder, &preparation, &mut operations);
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
    apply_folder_tidy_with(working_dir, operations, &SyncPolicy::from_env())
}

/// Perform the approved operations once the Dropbox gate releases the folder.
fn apply_folder_tidy_with(
    working_dir: String,
    operations: Vec<TidyOperation>,
    sync: &SyncPolicy,
) -> Result<Vec<TidyResult>, String> {
    let folder = PathBuf::from(&working_dir);
    if !folder.is_dir() {
        return Err(format!("Client folder not found: {}", working_dir));
    }
    if let Some(message) = sync.blocking_message(&folder) {
        return Err(message);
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
        let directory =
            std::env::temp_dir().join(format!("lily-tidy-{}-{}", label, Uuid::new_v4()));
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

    fn names(operations: &[TidyOperation]) -> Vec<(&str, String)> {
        operations
            .iter()
            .map(|operation| {
                (
                    operation.kind.as_str(),
                    Path::new(&operation.to)
                        .file_name()
                        .unwrap()
                        .to_string_lossy()
                        .to_string(),
                )
            })
            .collect()
    }

    #[test]
    fn a_loose_root_and_odd_category_names_are_proposed_for_moving() {
        let folder = temp_folder("structure");
        fs::write(folder.join("Questionnaire.pdf"), b"%PDF").unwrap();
        fs::write(folder.join("notes.txt"), b"note").unwrap();
        fs::create_dir_all(folder.join(SOURCE_DIR).join("Prior Docs")).unwrap();
        fs::create_dir_all(
            folder
                .join(SOURCE_DIR)
                .join("Notes and Correspondence"),
        )
        .unwrap();

        let operations = plan_folder_tidy(display(&folder)).unwrap();
        let kinds = names(&operations);

        assert!(kinds.contains(&("create-folder", DRAFTS_DIR.to_string())));
        assert!(kinds.contains(&("move", "notes.txt".to_string())));
        assert!(operations.iter().any(|operation| {
            operation.kind == "move"
                && operation
                    .to
                    .ends_with(&format!("{PREPARATION_DIR}/Questionnaire.pdf"))
        }));
        assert!(kinds.contains(&("rename", "Prior Documents".to_string())));
        assert!(kinds.contains(&("rename", "Correspondence and Notes".to_string())));
        let _ = fs::remove_dir_all(&folder);
    }

    #[test]
    fn every_client_folder_earns_the_six_lifecycle_stages() {
        let folder = temp_folder("stages");
        fs::write(folder.join("Questionnaire.pdf"), b"%PDF").unwrap();

        let operations = plan_folder_tidy(display(&folder)).unwrap();
        let created: Vec<String> = operations
            .iter()
            .filter(|operation| operation.kind == "create-folder")
            .map(|operation| {
                Path::new(&operation.to)
                    .file_name()
                    .unwrap()
                    .to_string_lossy()
                    .to_string()
            })
            .collect();

        assert_eq!(
            created,
            vec![
                SOURCE_DIR.to_string(),
                PREPARATION_DIR.to_string(),
                ENGAGEMENT_DIR.to_string(),
                DRAFTS_DIR.to_string(),
                FINALS_DIR.to_string(),
                SIGNED_DIR.to_string(),
            ]
        );
        let _ = fs::remove_dir_all(&folder);
    }

    #[test]
    fn old_stage_names_are_migrated_in_an_order_that_leaves_files_intact() {
        let folder = temp_folder("migrate");
        fs::write(folder.join("Questionnaire.pdf"), b"%PDF").unwrap();
        fs::create_dir_all(folder.join(LEGACY_SOURCE_DIR)).unwrap();
        fs::write(folder.join(LEGACY_SOURCE_DIR).join("old.pdf"), b"old").unwrap();
        fs::create_dir_all(folder.join(LEGACY_DRAFTS_DIR)).unwrap();
        write_docx(
            &folder.join(LEGACY_DRAFTS_DIR).join("Will - Client.docx"),
            false,
        );
        fs::create_dir_all(folder.join(LEGACY_EXECUTED_DIR)).unwrap();
        fs::write(
            folder.join(LEGACY_EXECUTED_DIR).join("Signed Will.pdf"),
            b"signed",
        )
        .unwrap();

        let operations = plan_folder_tidy(display(&folder)).unwrap();
        let first_migration = operations
            .iter()
            .position(|operation| operation.kind == "rename")
            .unwrap();
        let first_create = operations
            .iter()
            .position(|operation| operation.kind == "create-folder")
            .unwrap();
        assert!(
            first_migration < first_create,
            "renames must run before the stage folders are created: {:?}",
            names(&operations)
        );

        let results = apply_folder_tidy(display(&folder), operations).unwrap();
        assert!(results.iter().all(|result| result.ok), "{:?}", results);

        assert!(folder.join(SOURCE_DIR).join("old.pdf").is_file());
        assert!(folder.join(DRAFTS_DIR).join("Will - Client.docx").is_file());
        assert!(folder.join(SIGNED_DIR).join("Signed Will.pdf").is_file());
        for legacy in [LEGACY_SOURCE_DIR, LEGACY_DRAFTS_DIR, LEGACY_EXECUTED_DIR] {
            assert!(!folder.join(legacy).exists(), "{} still exists", legacy);
        }
        for stage in STAGE_DIRS {
            assert!(folder.join(stage).is_dir(), "{} was not created", stage);
        }
        let _ = fs::remove_dir_all(&folder);
    }

    #[test]
    fn the_immediate_predecessor_names_migrate_to_the_six_stage_folders() {
        let folder = temp_folder("predecessors");
        fs::create_dir_all(folder.join(LEGACY_SETUP_DIR)).unwrap();
        fs::write(folder.join(LEGACY_SETUP_DIR).join("old.pdf"), b"old").unwrap();
        fs::create_dir_all(folder.join(LEGACY_QUESTIONNAIRE_DIR)).unwrap();
        fs::write(
            folder.join(LEGACY_QUESTIONNAIRE_DIR).join("Questionnaire.pdf"),
            b"%PDF",
        )
        .unwrap();
        fs::create_dir_all(folder.join(LEGACY_SIGNINGS_DIR)).unwrap();
        fs::write(
            folder.join(LEGACY_SIGNINGS_DIR).join("Signed Will.pdf"),
            b"signed",
        )
        .unwrap();

        let operations = plan_folder_tidy(display(&folder)).unwrap();
        let results = apply_folder_tidy(display(&folder), operations).unwrap();
        assert!(results.iter().all(|result| result.ok), "{:?}", results);

        assert!(folder.join(SOURCE_DIR).join("old.pdf").is_file());
        assert!(folder
            .join(PREPARATION_DIR)
            .join("Questionnaire.pdf")
            .is_file());
        assert!(folder
            .join(SIGNED_DIR)
            .join("Signed Will.pdf")
            .is_file());
        for legacy in [
            LEGACY_SETUP_DIR,
            LEGACY_QUESTIONNAIRE_DIR,
            LEGACY_SIGNINGS_DIR,
        ] {
            assert!(!folder.join(legacy).exists(), "{} still exists", legacy);
        }
        for stage in STAGE_DIRS {
            assert!(folder.join(stage).is_dir(), "{} was not created", stage);
        }
        let _ = fs::remove_dir_all(&folder);
    }

    #[test]
    fn a_partially_migrated_stage_merges_into_the_folder_that_exists() {
        let folder = temp_folder("merge");
        fs::create_dir_all(folder.join(LEGACY_DRAFTS_DIR)).unwrap();
        write_docx(&folder.join(LEGACY_DRAFTS_DIR).join("Old.docx"), false);
        fs::create_dir_all(folder.join(DRAFTS_DIR)).unwrap();
        write_docx(&folder.join(DRAFTS_DIR).join("New.docx"), false);

        let operations = plan_folder_tidy(display(&folder)).unwrap();
        let results = apply_folder_tidy(display(&folder), operations.clone()).unwrap();
        assert!(
            results.iter().all(|result| result.ok),
            "{:?}\n{:?}",
            names(&operations),
            results
        );

        assert!(folder.join(DRAFTS_DIR).join("Old.docx").is_file());
        assert!(folder.join(DRAFTS_DIR).join("New.docx").is_file());
        assert!(!folder.join(LEGACY_DRAFTS_DIR).exists());
        let _ = fs::remove_dir_all(&folder);
    }

    #[test]
    fn questionnaire_files_move_into_preparation_while_loose_material_moves() {
        let folder = temp_folder("root-files");
        for name in [
            "Questionnaire.pdf",
            "Conversion Report.md",
            "Questionnaire Answers.json",
            "Questionnaire Validation.json",
            "Questionnaire Review.md",
            "Questionnaire Review Notes.md",
        ] {
            fs::write(folder.join(name), b"record").unwrap();
        }
        fs::write(folder.join("loose.txt"), b"note").unwrap();

        let operations = plan_folder_tidy(display(&folder)).unwrap();
        let moved: Vec<String> = operations
            .iter()
            .filter(|operation| operation.kind == "move")
            .map(|operation| {
                Path::new(&operation.from)
                    .file_name()
                    .unwrap()
                    .to_string_lossy()
                    .to_string()
            })
            .collect();

        for name in QUESTIONNAIRE_FILES {
            assert!(moved.contains(&name.to_string()), "{} did not move", name);
            assert!(operations.iter().any(|operation| operation.kind == "move"
                && operation.from.ends_with(name)
                && operation
                    .to
                    .ends_with(&format!("{PREPARATION_DIR}/{name}"))));
        }
        assert!(moved.contains(&"loose.txt".to_string()));
        assert!(!moved.contains(&"Questionnaire Review.md".to_string()));
        assert!(!moved.contains(&"Questionnaire Review Notes.md".to_string()));
        let _ = fs::remove_dir_all(&folder);
    }

    #[test]
    fn a_stage_folder_is_never_moved_into_the_source_stage() {
        let folder = temp_folder("no-nesting");
        for stage in STAGE_DIRS {
            fs::create_dir_all(folder.join(stage)).unwrap();
        }
        fs::write(folder.join("Questionnaire.pdf"), b"%PDF").unwrap();
        fs::write(folder.join("loose.txt"), b"note").unwrap();

        let operations = plan_folder_tidy(display(&folder)).unwrap();
        let source = folder.join(SOURCE_DIR);
        for operation in operations
            .iter()
            .filter(|operation| operation.kind == "move")
        {
            let destination = PathBuf::from(&operation.to);
            assert!(
                !destination.starts_with(&source)
                    || !is_stage_name(destination.file_name().unwrap().to_str().unwrap()),
                "a stage folder was nested inside Source: {:?}",
                operation
            );
        }
        assert!(operations
            .iter()
            .any(|operation| { operation.kind == "move" && operation.to.ends_with("loose.txt") }));
        let _ = fs::remove_dir_all(&folder);
    }

    #[test]
    fn applying_the_plan_moves_and_renames_without_losing_files() {
        let folder = temp_folder("apply");
        fs::write(folder.join("Questionnaire.pdf"), b"%PDF").unwrap();
        fs::write(folder.join("loose.txt"), b"note").unwrap();
        fs::create_dir_all(folder.join(SOURCE_DIR).join("Prior Docs")).unwrap();
        fs::write(
            folder
                .join(SOURCE_DIR)
                .join("Prior Docs")
                .join("old.pdf"),
            b"old",
        )
        .unwrap();
        fs::create_dir_all(folder.join(DRAFTS_DIR)).unwrap();
        write_docx(&folder.join(DRAFTS_DIR).join("Will - Client.docx"), true);
        write_docx(
            &folder.join(DRAFTS_DIR).join("GPOA - Client (review).docx"),
            false,
        );

        let operations = plan_folder_tidy(display(&folder)).unwrap();
        let results = apply_folder_tidy(display(&folder), operations).unwrap();
        assert!(results.iter().all(|result| result.ok), "{:?}", results);

        assert!(folder.join(SOURCE_DIR).join("loose.txt").is_file());
        assert!(folder
            .join(SOURCE_DIR)
            .join("Prior Documents")
            .join("old.pdf")
            .is_file());
        assert!(!folder.join(SOURCE_DIR).join("Prior Docs").exists());
        assert!(folder
            .join(DRAFTS_DIR)
            .join("Will - Client (review).docx")
            .is_file());
        assert!(folder.join(DRAFTS_DIR).join("GPOA - Client.docx").is_file());
        let _ = fs::remove_dir_all(&folder);
    }

    #[test]
    fn review_names_follow_the_tracked_changes() {
        assert_eq!("Will (review).docx", review_name("Will.docx", true));
        assert_eq!("Will.docx", review_name("Will.docx", false));
        assert_eq!(
            "Will (review).docx",
            review_name("Will (review).docx", true)
        );
        assert_eq!("Will.docx", review_name("Will (review).docx", false));
    }

    #[test]
    fn a_staged_source_folder_is_emptied_into_the_source_stage() {
        let folder = temp_folder("staged");
        fs::create_dir_all(folder.join(SOURCE_STAGING_DIR)).unwrap();
        fs::write(folder.join(SOURCE_STAGING_DIR).join("scan.pdf"), b"scan").unwrap();

        let operations = plan_folder_tidy(display(&folder)).unwrap();
        assert!(operations
            .iter()
            .any(|operation| { operation.kind == "move" && operation.from.ends_with("scan.pdf") }));
        let results = apply_folder_tidy(display(&folder), operations).unwrap();
        assert!(results.iter().all(|result| result.ok), "{:?}", results);
        assert!(folder.join(SOURCE_DIR).join("scan.pdf").is_file());
        assert!(!folder.join(SOURCE_STAGING_DIR).exists());
        let _ = fs::remove_dir_all(&folder);
    }

    #[test]
    fn a_dropbox_folder_that_is_not_up_to_date_is_not_changed() {
        let folder = temp_folder("dropbox");
        fs::write(folder.join("loose.txt"), b"note").unwrap();
        let operations = plan_folder_tidy(display(&folder)).unwrap();
        assert!(operations
            .iter()
            .any(|operation| { operation.kind == "move" && operation.from.ends_with("loose.txt") }));

        let policy = SyncPolicy::holding(folder.parent().unwrap(), "syncing", &folder);

        let error = apply_folder_tidy_with(display(&folder), operations, &policy).unwrap_err();
        assert!(error.contains("Dropbox reports \"syncing\""), "{}", error);
        assert!(folder.join("loose.txt").is_file());
        assert!(!folder.join(SOURCE_DIR).exists());
        let _ = fs::remove_dir_all(&folder);
    }
}
