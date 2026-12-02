// SPDX-License-Identifier: AGPL-3.0-or-later
//! The names every client folder shares.
//!
//! A client folder is the record, so the folder names, the root files, and the
//! generated files are spelled here once. Tidy, the drafting actions, and the
//! engagement reader all read the same constants rather than carrying their
//! own copies.

/// The four stages every client folder holds, in workflow order.
pub const INFORMATION_DIR: &str = "0 - Information";
pub const ENGAGEMENT_DIR: &str = "1 - Engagement";
pub const DRAFTS_DIR: &str = "2 - Drafts";
pub const SIGNED_DIR: &str = "3 - Signed";
pub const STAGE_DIRS: [&str; 4] = [INFORMATION_DIR, ENGAGEMENT_DIR, DRAFTS_DIR, SIGNED_DIR];

/// The folder names earlier layouts used, migrated by tidy.
pub const LEGACY_SOURCE_DIR: &str = "0 - Source Files";
pub const LEGACY_DRAFTS_DIR: &str = "1 - Drafts";
pub const LEGACY_EXECUTED_DIR: &str = "2 - Executed Docs";

/// Working files that stay at the root rather than moving into Information.
pub const QUESTIONNAIRE_PDF: &str = "Questionnaire.pdf";
pub const CONVERSION_REPORT: &str = "Conversion Report.md";
pub const QUESTIONNAIRE_ANSWERS: &str = "Questionnaire Answers.json";
/// The converter's validation receipt, which releases drafting only while the
/// PDF and answers it hashed are still the files in the folder.
pub const QUESTIONNAIRE_VALIDATION: &str = "Questionnaire Validation.json";
pub const ROOT_FILES: [&str; 4] = [
    QUESTIONNAIRE_PDF,
    CONVERSION_REPORT,
    QUESTIONNAIRE_ANSWERS,
    QUESTIONNAIRE_VALIDATION,
];

/// Generated engagement files, excluded from the evidence a reading considers.
pub const ENGAGEMENT_RECORD: &str = "Engagement.json";

/// The drafting run's own readable notes, written beside the drafts.
pub const REVIEW_NOTES: &str = "Review Notes.md";

/// The guidance file a drafting job writes so the agent knows the signing date.
pub const SIGNING_DATE_GUIDANCE: &str = "Signing Date.md";

/// The marker a review copy carries in its file name.
pub const REVIEW_SUFFIX: &str = " (review)";

/// Whether a directory name is one of the four stage folders, past or present.
pub fn is_stage_name(name: &str) -> bool {
    STAGE_DIRS.contains(&name)
        || name == LEGACY_SOURCE_DIR
        || name == LEGACY_DRAFTS_DIR
        || name == LEGACY_EXECUTED_DIR
}

/// Whether a root entry is a working file rather than loose client material.
pub fn is_root_file(name: &str) -> bool {
    if ROOT_FILES.contains(&name) {
        return true;
    }
    let lowered = name.to_lowercase();
    lowered.ends_with(".md") && (lowered.contains("review") || lowered.contains("notes"))
}
