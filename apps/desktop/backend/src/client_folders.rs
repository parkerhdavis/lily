// SPDX-License-Identifier: AGPL-3.0-or-later
//! The names every client folder shares.
//!
//! A client folder is the record, so the lifecycle folders, the questionnaire
//! working files, and the generated files are spelled here once. Tidy, the
//! drafting actions, the finals action, and the engagement reader all read the
//! same constants rather than carrying their own copies.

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

/// The marker a review copy carries in its file name.
pub const REVIEW_SUFFIX: &str = " (review)";

/// Whether a directory name is one of the lifecycle folders, past or present.
pub fn is_stage_name(name: &str) -> bool {
    STAGE_DIRS.contains(&name) || LEGACY_STAGES.iter().any(|(legacy, _)| *legacy == name)
}

/// Whether a root entry is a working file rather than loose client material.
pub fn is_root_file(name: &str) -> bool {
    if QUESTIONNAIRE_FILES.contains(&name) {
        return true;
    }
    let lowered = name.to_lowercase();
    lowered.ends_with(".md") && (lowered.contains("review") || lowered.contains("notes"))
}
