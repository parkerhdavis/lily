// SPDX-License-Identifier: AGPL-3.0-or-later
//! The client record the questionnaire importer produces.
//!
//! The new pipeline never persists this record as a `.lily` file. It is built
//! in memory from the filled questionnaire, returned to the CLI as JSON, and
//! used by the drafting plan. The types here are the subset of the old client
//! record that the importer and the document plan still read.

use chrono::{DateTime, Utc};
use serde::{Deserialize, Serialize};
use std::collections::{BTreeMap, HashMap};
use std::fs;
use std::path::Path;

/// The schema version the importer writes into a client record.
pub const CURRENT_VERSION: u32 = 5;

/// Write content to a file atomically: write a temporary file in the same
/// directory, then rename over the target.
pub fn atomic_write(path: &Path, content: &str) -> Result<(), String> {
    atomic_write_bytes(path, content.as_bytes())
}

/// Binary variant of [`atomic_write`].
pub fn atomic_write_bytes(path: &Path, content: &[u8]) -> Result<(), String> {
    let parent = path
        .parent()
        .ok_or_else(|| "Cannot determine parent directory".to_string())?;
    let tmp_path = parent.join(format!(
        ".{}.tmp",
        path.file_name()
            .map(|name| name.to_string_lossy().to_string())
            .unwrap_or_else(|| "file".to_string())
    ));
    fs::write(&tmp_path, content).map_err(|error| format!("Failed to write temp file: {}", error))?;
    fs::rename(&tmp_path, path).map_err(|error| {
        let _ = fs::remove_file(&tmp_path);
        format!("Failed to rename temp file: {}", error)
    })?;
    Ok(())
}

/// A contact associated with a client: a person referenced across documents.
#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
pub struct Contact {
    pub id: String,
    pub full_name: String,
    pub first_name: String,
    #[serde(default)]
    pub middle_name: String,
    pub last_name: String,
    pub relationship: String,
    #[serde(default)]
    pub other_relationship: String,
    pub phone: String,
    pub email: String,
    pub address: String,
    pub city: String,
    pub state: String,
    pub zip: String,
    #[serde(default)]
    pub is_minor: bool,
    /// The name the client prefers to be called by.
    #[serde(default, skip_serializing_if = "String::is_empty")]
    pub preferred_name: String,
    /// Other names the client has used.
    #[serde(default, skip_serializing_if = "String::is_empty")]
    pub other_names: String,
    /// Date of birth as written on the questionnaire.
    #[serde(default, skip_serializing_if = "String::is_empty")]
    pub date_of_birth: String,
    /// Roster number from the PDF questionnaire.
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub roster_number: Option<u32>,
}

/// One person or a shared group in a role that can be held in succession.
#[derive(Debug, Clone, Serialize, Deserialize, Default)]
pub struct RoleAssignment {
    #[serde(default)]
    pub contact_ids: Vec<String>,
    #[serde(default, skip_serializing_if = "HashMap::is_empty")]
    pub values: HashMap<String, String>,
}

/// A role bound to a contact, a list of contacts, or an ordered succession.
#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct ContactBinding {
    pub contact_id: Option<String>,
    pub variable_mappings: HashMap<String, String>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub contact_ids: Option<Vec<String>>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub assignments: Option<Vec<RoleAssignment>>,
}

/// Status of a required document in the client workflow.
#[derive(Debug, Clone, Default, Serialize, Deserialize, PartialEq)]
#[serde(rename_all = "snake_case")]
pub enum DocumentStatus {
    #[default]
    NotStarted,
    Drafting,
    Reviewing,
    Complete,
    Executed,
}

/// The lifecycle stage a required document is prepared or drafted into.
#[derive(Debug, Clone, Default, Serialize, Deserialize, PartialEq, Eq)]
#[serde(rename_all = "snake_case")]
pub enum DocumentStage {
    /// The unsigned engagement letter in `1 - Preparation`.
    Preparation,
    /// A review copy in `3 - Drafts`.
    #[default]
    Drafts,
}

impl DocumentStage {
    pub fn as_str(&self) -> &'static str {
        match self {
            Self::Preparation => "preparation",
            Self::Drafts => "drafts",
        }
    }
}

/// A document the questionnaire calls for, with its drafting state.
#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct RequiredDocument {
    pub id: String,
    pub template_rel_path: String,
    pub status: DocumentStatus,
    pub document_filename: Option<String>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub proposed_filename: Option<String>,
    #[serde(default)]
    pub notes: String,
    #[serde(default, skip_serializing_if = "Vec::is_empty")]
    pub signed_artifacts: Vec<SignedArtifact>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub client_key: Option<String>,
    #[serde(default = "default_true")]
    pub draft_ready: bool,
    /// Where the document is drafted. An older record has no field, and every
    /// document it names is a review draft.
    #[serde(default)]
    pub stage: DocumentStage,
}

fn default_true() -> bool {
    true
}

/// The second client in a joint matter.
#[derive(Debug, Clone, Default, Serialize, Deserialize)]
pub struct ClientProfile {
    #[serde(default)]
    pub first_name: String,
    #[serde(default)]
    pub middle_name: String,
    #[serde(default)]
    pub last_name: String,
    #[serde(default)]
    pub other_names: String,
    #[serde(default)]
    pub preferred_name: String,
    #[serde(default)]
    pub date_of_birth: String,
    #[serde(default)]
    pub phone: String,
    #[serde(default)]
    pub email: String,
    #[serde(default)]
    pub address: String,
    #[serde(default)]
    pub city: String,
    #[serde(default)]
    pub state: String,
    #[serde(default)]
    pub zip: String,
    #[serde(default)]
    pub county: String,
}

/// The questionnaire PDF that produced this client.
#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct QuestionnairePdf {
    pub filename: String,
    pub sha256: String,
    pub imported_at: DateTime<Utc>,
    pub field_map_version: u32,
}

/// Estate worksheet rows captured from the questionnaire.
#[derive(Debug, Clone, Default, Serialize, Deserialize)]
pub struct EstateWorksheet {
    #[serde(default, skip_serializing_if = "Vec::is_empty")]
    pub real_property: Vec<BTreeMap<String, String>>,
    #[serde(default, skip_serializing_if = "Vec::is_empty")]
    pub accounts: Vec<BTreeMap<String, String>>,
    #[serde(default, skip_serializing_if = "Vec::is_empty")]
    pub insurance: Vec<BTreeMap<String, String>>,
    #[serde(default, skip_serializing_if = "Vec::is_empty")]
    pub businesses: Vec<BTreeMap<String, String>>,
    #[serde(default, skip_serializing_if = "Vec::is_empty")]
    pub liabilities: Vec<BTreeMap<String, String>>,
    #[serde(default, skip_serializing_if = "Vec::is_empty")]
    pub gifts: Vec<BTreeMap<String, String>>,
    #[serde(default, skip_serializing_if = "String::is_empty")]
    pub notes: String,
}

/// A signed PDF stored in the client folder.
#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct SignedArtifact {
    pub filename: String,
    pub attached_at: DateTime<Utc>,
    pub sha256: String,
    pub size: u64,
}

/// Where the client stands in the engagement workflow.
#[derive(Debug, Clone, Copy, Default, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum WorkflowStage {
    #[default]
    Intake,
    Questionnaire,
    Engagement,
    Signed,
    Drafting,
    Review,
    Complete,
}

/// The in-memory client record the questionnaire importer produces.
#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct LilyFile {
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub lily_type: Option<String>,
    pub lily_version: u32,
    #[serde(default)]
    pub workflow_stage: WorkflowStage,
    pub variables: HashMap<String, String>,
    #[serde(default)]
    pub contacts: Vec<Contact>,
    #[serde(default)]
    pub contact_bindings: HashMap<String, ContactBinding>,
    #[serde(default)]
    pub required_documents: Vec<RequiredDocument>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub co_client: Option<ClientProfile>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub questionnaire_pdf: Option<QuestionnairePdf>,
    #[serde(default, skip_serializing_if = "BTreeMap::is_empty")]
    pub client_roles: BTreeMap<String, BTreeMap<String, ContactBinding>>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub estate: Option<EstateWorksheet>,
}

impl Default for LilyFile {
    fn default() -> Self {
        Self {
            lily_type: Some("client".to_string()),
            lily_version: CURRENT_VERSION,
            workflow_stage: WorkflowStage::default(),
            variables: HashMap::new(),
            contacts: Vec::new(),
            contact_bindings: HashMap::new(),
            required_documents: Vec::new(),
            co_client: None,
            questionnaire_pdf: None,
            client_roles: BTreeMap::new(),
            estate: None,
        }
    }
}

/// Open a file using the OS default application.
#[tauri::command]
pub fn open_file_in_os(file_path: String) -> Result<(), String> {
    let path = Path::new(&file_path);
    if !path.exists() {
        return Err(format!("File not found: {}", file_path));
    }

    #[cfg(target_os = "linux")]
    let result = std::process::Command::new("xdg-open")
        .arg(&file_path)
        .spawn();

    #[cfg(target_os = "macos")]
    let result = std::process::Command::new("open").arg(&file_path).spawn();

    #[cfg(target_os = "windows")]
    let result = std::process::Command::new("cmd")
        .args(["/C", "start", "", &file_path])
        .spawn();

    result.map_err(|e| format!("Failed to open file: {}", e))?;
    Ok(())
}
