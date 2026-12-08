// SPDX-License-Identifier: AGPL-3.0-or-later
//! The names every client folder shares.
//!
//! A client folder is the record, so the lifecycle folders, the questionnaire
//! working files, and the generated files are spelled here once. Tidy, the
//! drafting actions, the finals action, and the engagement reader all read the
//! same constants rather than carrying their own copies.

use std::fs;
use std::path::{Path, PathBuf};

/// The lifecycle stages every client folder holds, in workflow order.
pub const SOURCE_DIR: &str = "0 - Source";
pub const PREPARATION_DIR: &str = "1 - Preparation";
pub const ENGAGEMENT_DIR: &str = "2 - Engagement";
pub const DRAFTS_DIR: &str = "3 - Drafts";
pub const FINALS_DIR: &str = "4 - Finals";
pub const SIGNED_DIR: &str = "5 - Signed";
pub const STAGE_DIRS: [&str; 6] = [
    SOURCE_DIR,
    PREPARATION_DIR,
    ENGAGEMENT_DIR,
    DRAFTS_DIR,
    FINALS_DIR,
    SIGNED_DIR,
];

/// The folder names earlier layouts used, migrated by tidy. Highest slot
/// first, so a rename never lands on a folder that is itself waiting to move.
pub const LEGACY_SIGNINGS_DIR: &str = "4 - Signings";
pub const LEGACY_SIGNED_DIR: &str = "3 - Signed";
pub const LEGACY_EXECUTED_DIR: &str = "2 - Executed Docs";
pub const LEGACY_CANONICAL_DRAFTS_DIR: &str = "2 - Drafts";
pub const LEGACY_DRAFTS_DIR: &str = "1 - Drafts";
pub const LEGACY_QUESTIONNAIRE_DIR: &str = "1 - Questionnaire";
pub const LEGACY_ENGAGEMENT_DIR: &str = "1 - Engagement";
pub const LEGACY_SETUP_DIR: &str = "0 - Setup";
pub const LEGACY_INFORMATION_DIR: &str = "0 - Information";
pub const LEGACY_SOURCE_DIR: &str = "0 - Source Files";

/// Earlier folder names and the lifecycle folder that now holds their work.
pub const LEGACY_STAGES: [(&str, &str); 10] = [
    (LEGACY_SIGNINGS_DIR, SIGNED_DIR),
    (LEGACY_SIGNED_DIR, SIGNED_DIR),
    (LEGACY_EXECUTED_DIR, SIGNED_DIR),
    (LEGACY_CANONICAL_DRAFTS_DIR, DRAFTS_DIR),
    (LEGACY_DRAFTS_DIR, DRAFTS_DIR),
    (LEGACY_QUESTIONNAIRE_DIR, PREPARATION_DIR),
    (LEGACY_ENGAGEMENT_DIR, ENGAGEMENT_DIR),
    (LEGACY_SETUP_DIR, SOURCE_DIR),
    (LEGACY_INFORMATION_DIR, SOURCE_DIR),
    (LEGACY_SOURCE_DIR, SOURCE_DIR),
];

/// The two document stages a questionnaire requirement can draft into.
pub const PREPARATION_STAGE: &str = "preparation";
pub const DRAFTS_STAGE: &str = "drafts";

/// The folder a document stage writes into.
pub fn stage_folder(stage: &str) -> &'static str {
    match stage {
        PREPARATION_STAGE => PREPARATION_DIR,
        _ => DRAFTS_DIR,
    }
}

/// Working files the preparation step owns. They lived at the client root
/// before the lifecycle folders existed; tidy moves them in.
pub const QUESTIONNAIRE_PDF: &str = "Questionnaire.pdf";
pub const CONVERSION_REPORT: &str = "Conversion Report.md";
pub const QUESTIONNAIRE_ANSWERS: &str = "Questionnaire Answers.json";
/// The converter's validation receipt, which releases drafting only while the
/// PDF and answers it hashed are still the files in the folder.
pub const QUESTIONNAIRE_VALIDATION: &str = "Questionnaire Validation.json";
pub const QUESTIONNAIRE_FILES: [&str; 4] = [
    QUESTIONNAIRE_PDF,
    CONVERSION_REPORT,
    QUESTIONNAIRE_ANSWERS,
    QUESTIONNAIRE_VALIDATION,
];

/// The prefixes a client-qualified questionnaire and conversion report carry.
pub const QUESTIONNAIRE_PREFIX: &str = "Questionnaire - ";
pub const REPORT_PREFIX: &str = "Conversion Report - ";

/// Generated engagement files, excluded from the evidence a reading considers.
pub const ENGAGEMENT_RECORD: &str = "Engagement.json";

/// The drafting run's own readable notes, written beside the draft-stage files.
pub const REVIEW_NOTES: &str = "Review Notes.md";
/// The preparation run's own readable notes, written beside the engagement letter.
pub const PREPARATION_NOTES: &str = "Preparation Notes.md";

/// The guidance file a drafting job writes so the agent knows the signing date.
pub const SIGNING_DATE_GUIDANCE: &str = "Signing Date.md";
/// The guidance file a preparation job writes so the agent dates the letter.
pub const LETTER_DATE_GUIDANCE: &str = "Letter Date.md";

/// Whether a file name is the current questionnaire, fixed or qualified.
pub fn is_questionnaire_name(name: &str) -> bool {
    name == QUESTIONNAIRE_PDF
        || (name.starts_with(QUESTIONNAIRE_PREFIX) && name.to_lowercase().ends_with(".pdf"))
}

/// Whether a file name is the conversion report, fixed or qualified.
pub fn is_report_name(name: &str) -> bool {
    name == CONVERSION_REPORT
        || (name.starts_with(REPORT_PREFIX) && name.to_lowercase().ends_with(".md"))
}

/// Whether a root entry is a preparation working file rather than loose
/// client material.
pub fn is_preparation_file(name: &str) -> bool {
    QUESTIONNAIRE_FILES.contains(&name)
        || is_questionnaire_name(name)
        || is_report_name(name)
}

/// Whether a directory name is one of the lifecycle folders, past or present.
pub fn is_stage_name(name: &str) -> bool {
    STAGE_DIRS.contains(&name) || LEGACY_STAGES.iter().any(|(legacy, _)| *legacy == name)
}

/// The current questionnaire or conversion report, in either its fixed or its
/// client-qualified name. More than one candidate is a conflict the attorney
/// settles, not a choice the app guesses.
#[derive(Debug, Clone)]
pub struct CurrentFile {
    pub candidates: Vec<PathBuf>,
    pub problem: Option<String>,
}

impl CurrentFile {
    pub fn path(&self) -> Option<&Path> {
        (self.problem.is_none() && self.candidates.len() == 1)
            .then(|| self.candidates[0].as_path())
    }
}

/// Find the current questionnaire: `Questionnaire.pdf`, or exactly one
/// `Questionnaire - <Name>.pdf`. Both at once is the conflict.
pub fn current_questionnaire(folder: &Path) -> Result<CurrentFile, String> {
    find_current(
        &folder.join(PREPARATION_DIR),
        QUESTIONNAIRE_PDF,
        is_questionnaire_name,
        "questionnaire",
    )
}

fn find_current(
    folder: &Path,
    fixed: &str,
    matches: fn(&str) -> bool,
    label: &str,
) -> Result<CurrentFile, String> {
    if !folder.is_dir() {
        return Ok(CurrentFile {
            candidates: Vec::new(),
            problem: Some(format!("No {label} in {}", folder.display())),
        });
    }
    let mut candidates = Vec::new();
    let mut entries = fs::read_dir(folder)
        .map_err(|error| format!("Failed to read {}: {}", folder.display(), error))?
        .collect::<Result<Vec<_>, _>>()
        .map_err(|error| format!("Failed to read {}: {}", folder.display(), error))?;
    entries.sort_by_key(|entry| entry.file_name());
    for entry in entries {
        let path = entry.path();
        if !path.is_file() || path.is_symlink() {
            continue;
        }
        let name = entry.file_name().to_string_lossy().to_string();
        if matches(&name) {
            candidates.push(path);
        }
    }
    let fixed_path = folder.join(fixed);
    if fixed_path.is_file() && !candidates.iter().any(|path| path == &fixed_path) {
        candidates.push(fixed_path);
        candidates.sort();
    }
    let problem = match candidates.len() {
        0 => Some(format!("No {label} in {}", folder.display())),
        1 => None,
        _ => Some(format!(
            "More than one {label} is in {}; settle which is current.",
            folder.display()
        )),
    };
    Ok(CurrentFile { candidates, problem })
}

/// Whether a root entry is a working file rather than loose client material.
pub fn is_root_file(name: &str) -> bool {
    if is_preparation_file(name) {
        return true;
    }
    let lowered = name.to_lowercase();
    lowered.ends_with(".md") && (lowered.contains("review") || lowered.contains("notes"))
}

#[cfg(test)]
mod tests {
    use super::*;
    use uuid::Uuid;

    fn temp_folder(label: &str) -> PathBuf {
        let directory =
            std::env::temp_dir().join(format!("lily-folders-{}-{}", label, Uuid::new_v4()));
        fs::create_dir_all(&directory).unwrap();
        directory
    }

    #[test]
    fn the_fixed_questionnaire_is_found() {
        let folder = temp_folder("fixed-questionnaire");
        let preparation = folder.join(PREPARATION_DIR);
        fs::create_dir_all(&preparation).unwrap();
        fs::write(preparation.join(QUESTIONNAIRE_PDF), b"%PDF").unwrap();
        let current = current_questionnaire(&folder).unwrap();
        assert_eq!(
            QUESTIONNAIRE_PDF,
            current
                .path()
                .unwrap()
                .file_name()
                .and_then(|name| name.to_str())
                .unwrap()
        );
    }

    #[test]
    fn a_client_qualified_questionnaire_is_found() {
        let folder = temp_folder("qualified-questionnaire");
        let preparation = folder.join(PREPARATION_DIR);
        fs::create_dir_all(&preparation).unwrap();
        fs::write(
            preparation.join("Questionnaire - Jessie and Timothy Flanagan.pdf"),
            b"%PDF",
        )
        .unwrap();
        let current = current_questionnaire(&folder).unwrap();
        assert!(current.problem.is_none());
        assert!(current
            .path()
            .unwrap()
            .ends_with("Questionnaire - Jessie and Timothy Flanagan.pdf"));
    }

    #[test]
    fn two_questionnaires_are_a_conflict() {
        let folder = temp_folder("two-questionnaires");
        let preparation = folder.join(PREPARATION_DIR);
        fs::create_dir_all(&preparation).unwrap();
        fs::write(preparation.join(QUESTIONNAIRE_PDF), b"%PDF").unwrap();
        fs::write(preparation.join("Questionnaire - Flanagan.pdf"), b"%PDF").unwrap();
        let current = current_questionnaire(&folder).unwrap();
        assert!(current.path().is_none());
        assert!(current.problem.unwrap().contains("More than one"));
    }

    #[test]
    fn the_work_files_move_with_their_qualified_names() {
        assert!(is_preparation_file(QUESTIONNAIRE_PDF));
        assert!(is_preparation_file("Questionnaire - Flanagan.pdf"));
        assert!(is_preparation_file("Conversion Report - Flanagan.md"));
        assert!(!is_preparation_file("Flanagan Deed.pdf"));
    }
}
