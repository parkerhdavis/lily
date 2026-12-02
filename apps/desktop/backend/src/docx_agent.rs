// SPDX-License-Identifier: AGPL-3.0-or-later
//! Agent-first DOCX drafting: copied documents, minimal edits, and reviewed candidates.

use crate::history::VersionDiffLine;
use crate::lily_file::{DocumentMeta, DocumentStatus, RequiredDocument};
use crate::plan::AgentFlag;
use crate::provenance::{
    AgentProvenance, ApprovalEvent, DraftProvenance, FlagSummary, RENDERER_VERSION,
};
use chrono::Utc;
use serde::{Deserialize, Serialize};
use serde_json::Value;
use std::collections::{BTreeMap, HashMap};
use std::fs;
use std::path::{Path, PathBuf};
use std::process::Command;
use uuid::Uuid;

#[derive(Debug, Clone, Serialize, Deserialize)]
struct AgentExecution {
    command: String,
    model: Option<String>,
    prompt_sha256: String,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
struct LayoutEvidence {
    #[serde(default)]
    images: Vec<String>,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
struct DocxAgentDraftResult {
    candidate: String,
    edit_report: String,
    review: String,
    flags: Vec<AgentFlag>,
    summary: String,
    layout: LayoutEvidence,
    candidate_sha256: String,
    approvable: bool,
    agent: AgentExecution,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
struct RequestContext {
    working_dir: String,
    document_id: String,
    template_rel_path: String,
    base: String,
    proposed_filename: String,
}

#[derive(Debug, Clone, Serialize)]
pub struct DocxAgentCandidateReport {
    candidate_path: String,
    candidate_html: String,
    diff: Vec<VersionDiffLine>,
    flags: Vec<AgentFlag>,
    summary: String,
    reviewed_pages: Vec<String>,
    candidate_sha256: String,
    approvable: bool,
    document_id: String,
    proposed_filename: String,
}

fn expand_home(value: &str) -> PathBuf {
    if let Some(rest) = value.strip_prefix("~/") {
        if let Some(home) = dirs::home_dir() {
            return home.join(rest);
        }
    }
    PathBuf::from(value)
}

pub(crate) fn repository(agent_repo_dir: Option<String>) -> Result<PathBuf, String> {
    let configured = agent_repo_dir
        .as_deref()
        .filter(|value| !value.trim().is_empty())
        .map(expand_home)
        .or_else(|| {
            dirs::home_dir()
                .map(|home| home.join("Software").join("lily"))
                .filter(|path| path.is_dir())
        });
    let repository = configured.ok_or_else(|| {
        "Set the Lily repository in Settings before drafting with the agent".to_string()
    })?;
    if !repository.join("scripts/lily").is_file() {
        return Err(format!(
            "The Lily agent CLI was not found under {}",
            repository.display()
        ));
    }
    Ok(repository)
}

fn requirement(
    lily: &crate::lily_file::LilyFile,
    document_id: &str,
) -> Result<RequiredDocument, String> {
    let requirement = lily
        .required_documents
        .iter()
        .find(|document| document.id == document_id)
        .ok_or_else(|| format!("Required document '{}' not found", document_id))?
        .clone();
    if !requirement.draft_ready {
        return Err(requirement.notes.clone());
    }
    Ok(requirement)
}

fn proposed_filename(
    working_dir: &Path,
    lily: &crate::lily_file::LilyFile,
    requirement: &RequiredDocument,
) -> String {
    if let Some(filename) = &requirement.document_filename {
        return filename.clone();
    }
    let proposed = requirement.proposed_filename.clone().unwrap_or_else(|| {
        let stem = Path::new(&requirement.template_rel_path)
            .file_stem()
            .and_then(|value| value.to_str())
            .unwrap_or("Document");
        format!("{}.docx", stem)
    });
    if !lily.documents.contains_key(&proposed) && !working_dir.join(&proposed).exists() {
        return proposed;
    }
    let stem = Path::new(&proposed)
        .file_stem()
        .and_then(|value| value.to_str())
        .unwrap_or("Document");
    for index in 2.. {
        let candidate = format!("{} ({}).docx", stem, index);
        if !lily.documents.contains_key(&candidate) && !working_dir.join(&candidate).exists() {
            return candidate;
        }
    }
    unreachable!()
}

fn base_document(
    working_dir: &Path,
    templates_dir: &Path,
    requirement: &RequiredDocument,
) -> Result<PathBuf, String> {
    let base = match &requirement.document_filename {
        Some(filename) => working_dir.join(filename),
        None => templates_dir.join(&requirement.template_rel_path),
    };
    if !base.is_file() {
        return Err(format!("Base document not found: {}", base.display()));
    }
    Ok(base)
}

fn flag_summary(flags: &[AgentFlag]) -> FlagSummary {
    let mut summary = FlagSummary {
        total: flags.len(),
        ..FlagSummary::default()
    };
    for flag in flags {
        match flag.severity.as_str() {
            "gap" | "error" => summary.gaps += 1,
            "warning" => summary.warnings += 1,
            _ => summary.info += 1,
        }
    }
    summary
}

fn read_result(output_dir: &Path) -> Result<DocxAgentDraftResult, String> {
    let path = output_dir.join("draft-result.json");
    let text = fs::read_to_string(&path)
        .map_err(|error| format!("Failed to read {}: {}", path.display(), error))?;
    serde_json::from_str(&text)
        .map_err(|error| format!("Failed to parse {}: {}", path.display(), error))
}

fn client_scope(requirement: &RequiredDocument) -> String {
    match requirement.client_key.as_deref() {
		Some("a") => "Draft for client A (the primary client). Use the primary client's identity and client_roles.a assignments.".to_string(),
		Some("b") => "Draft for client B (the co-client). Use the co-client's identity and client_roles.b assignments, not the primary client's.".to_string(),
		_ => "This is a joint document. Use both clients' identities and the shared assignments as appropriate.".to_string(),
	}
}

/// Run the agent-first editor and return only a reviewed temporary candidate.
#[tauri::command]
pub fn run_docx_agent(
    working_dir: String,
    document_id: String,
    templates_dir: String,
    agent_command: Option<String>,
    agent_model: Option<String>,
    agent_repo_dir: Option<String>,
    guidance_paths: Option<Vec<String>>,
) -> Result<DocxAgentCandidateReport, String> {
    let working = Path::new(&working_dir);
    let lily = crate::lily_file::read_lily_file(&working_dir)?;
    let requirement = requirement(&lily, &document_id)?;
    let base = base_document(working, Path::new(&templates_dir), &requirement)?;
    let filename = proposed_filename(working, &lily, &requirement);
    let repository = repository(agent_repo_dir)?;
    let output_dir = repository
        .join(".tmp")
        .join("docx-agent")
        .join(Uuid::new_v4().to_string());
    fs::create_dir_all(&output_dir)
        .map_err(|error| format!("Failed to create {}: {}", output_dir.display(), error))?;
    let scope_path = output_dir.join("client-scope.md");
    fs::write(&scope_path, client_scope(&requirement))
        .map_err(|error| format!("Failed to write client-scope guidance: {}", error))?;
    let context = RequestContext {
        working_dir: working_dir.clone(),
        document_id: document_id.clone(),
        template_rel_path: requirement.template_rel_path.clone(),
        base: base.to_string_lossy().to_string(),
        proposed_filename: filename.clone(),
    };
    fs::write(
        output_dir.join("request.json"),
        serde_json::to_string_pretty(&context).map_err(|error| error.to_string())?,
    )
    .map_err(|error| format!("Failed to record the drafting request: {}", error))?;

    let mut command = Command::new(repository.join("scripts/lily"));
    command
        .arg("docx")
        .arg("draft-agent")
        .arg("--base")
        .arg(&base)
        .arg("--client-dir")
        .arg(working)
        .arg("--output-dir")
        .arg(&output_dir)
        .arg("--guidance")
        .arg(&scope_path);
    for guidance in guidance_paths.unwrap_or_default() {
        command.arg("--guidance").arg(guidance);
    }
    if let Some(agent) = agent_command
        .as_deref()
        .filter(|value| !value.trim().is_empty())
    {
        command.arg("--agent-command").arg(agent);
    }
    if let Some(model) = agent_model
        .as_deref()
        .filter(|value| !value.trim().is_empty())
    {
        command.arg("--agent-model").arg(model);
    }
    let output = command
        .output()
        .map_err(|error| format!("Failed to start the DOCX drafting workflow: {}", error))?;
    if !output.status.success() {
        let stderr = String::from_utf8_lossy(&output.stderr);
        let stdout = String::from_utf8_lossy(&output.stdout);
        return Err(format!(
            "The DOCX drafting workflow failed: {}{}",
            stderr.trim(),
            if stdout.trim().is_empty() {
                String::new()
            } else {
                format!("\n{}", stdout.trim())
            }
        ));
    }
    let result = read_result(&output_dir)?;
    let candidate = Path::new(&result.candidate);
    let candidate_html = crate::docx_ops::get_document_html(result.candidate.clone())?;
    let diff = crate::history::diff_document_pair_paths(&base, candidate)?;
    Ok(DocxAgentCandidateReport {
        candidate_path: result.candidate,
        candidate_html,
        diff,
        flags: result.flags,
        summary: result.summary,
        reviewed_pages: result.layout.images,
        candidate_sha256: result.candidate_sha256,
        approvable: result.approvable,
        document_id,
        proposed_filename: filename,
    })
}

fn read_json(path: &Path) -> Result<Value, String> {
    let text = fs::read_to_string(path)
        .map_err(|error| format!("Failed to read {}: {}", path.display(), error))?;
    serde_json::from_str(&text)
        .map_err(|error| format!("Failed to parse {}: {}", path.display(), error))
}

fn retain_provenance(output_dir: &Path, candidate_hash: &str) -> Result<PathBuf, String> {
    let root = dirs::data_local_dir()
        .ok_or_else(|| "Could not determine the local data directory".to_string())?
        .join("lily")
        .join("edit-provenance")
        .join(candidate_hash);
    fs::create_dir_all(&root)
        .map_err(|error| format!("Failed to create edit provenance store: {}", error))?;
    for name in [
        "edits.json",
        "verified-edit-report.json",
        "review.json",
        "flags.json",
        "summary.md",
        "agent-prompt.md",
    ] {
        let source = output_dir.join(name);
        if source.is_file() {
            fs::copy(&source, root.join(name))
                .map_err(|error| format!("Failed to retain {}: {}", source.display(), error))?;
        }
    }
    Ok(root)
}

/// Approve a reviewed candidate and write it into the client folder.
#[tauri::command]
pub fn approve_docx_agent_candidate(
    working_dir: String,
    document_id: String,
    candidate_path: String,
    approved_by: Option<String>,
) -> Result<String, String> {
    let candidate = Path::new(&candidate_path);
    let output_dir = candidate
        .parent()
        .ok_or_else(|| "Candidate has no parent directory".to_string())?;
    let result = read_result(output_dir)?;
    if !result.approvable {
        return Err(
            "The candidate has unresolved errors or gaps, or its agent review is incomplete"
                .to_string(),
        );
    }
    let actual_candidate = candidate
        .canonicalize()
        .map_err(|error| format!("Candidate not found: {}", error))?;
    let reviewed_candidate = Path::new(&result.candidate)
        .canonicalize()
        .map_err(|error| format!("Reviewed candidate not found: {}", error))?;
    if actual_candidate != reviewed_candidate {
        return Err("The approved file is not the reviewed candidate".to_string());
    }
    let candidate_bytes = fs::read(candidate).map_err(|error| error.to_string())?;
    let candidate_hash = crate::provenance::sha256_hex(&candidate_bytes);
    if candidate_hash != result.candidate_sha256 {
        return Err("The candidate changed after its review".to_string());
    }
    let context: RequestContext =
        serde_json::from_value(read_json(&output_dir.join("request.json"))?)
            .map_err(|error| format!("Invalid drafting request: {}", error))?;
    if context.working_dir != working_dir || context.document_id != document_id {
        return Err("The candidate belongs to a different drafting request".to_string());
    }
    let lily = crate::lily_file::read_lily_file(&working_dir)?;
    let requirement = requirement(&lily, &document_id)?;
    let base = PathBuf::from(&context.base);
    if !base.is_file() {
        return Err("The base document is no longer available".to_string());
    }
    let edit_report = read_json(&output_dir.join("verified-edit-report.json"))?;
    if edit_report.get("base_sha256").and_then(Value::as_str)
        != Some(
            crate::provenance::sha256_hex(&fs::read(&base).map_err(|error| error.to_string())?)
                .as_str(),
        )
    {
        return Err(
            "The template or existing document changed after the candidate was drafted".to_string(),
        );
    }
    if edit_report.pointer("/fidelity/ok").and_then(Value::as_bool) != Some(true)
        || edit_report.get("candidate_sha256").and_then(Value::as_str)
            != Some(candidate_hash.as_str())
    {
        return Err(
            "The candidate does not have a passing formatting-fidelity receipt".to_string(),
        );
    }
    let review = read_json(&output_dir.join("review.json"))?;
    if review.get("candidate_sha256").and_then(Value::as_str) != Some(candidate_hash.as_str())
        || review.get("content_reviewed").and_then(Value::as_bool) != Some(true)
        || review.get("formatting_reviewed").and_then(Value::as_bool) != Some(true)
    {
        return Err("The candidate does not have a complete agent review".to_string());
    }

    let working = Path::new(&working_dir);
    let filename = proposed_filename(working, &lily, &requirement);
    if filename != context.proposed_filename {
        return Err("The proposed document filename changed after drafting".to_string());
    }
    let destination = working.join(&filename);
    if requirement.document_filename.is_some() {
        crate::history::snapshot_document_path(&destination.to_string_lossy())?;
    }
    crate::lily_file::backup_client_lily(&working_dir)?;
    let provenance_dir = retain_provenance(output_dir, &candidate_hash)?;
    let now = Utc::now();
    let client_data_hash = crate::provenance::client_data_hash(&lily, Some(&filename));
    let edit_script = output_dir.join("edits.json");
    let mut updated = lily;
    let provenance = DraftProvenance {
        generated_at: now,
        plan_id: "docx-edit".to_string(),
        plan_version: 1,
        renderer_version: RENDERER_VERSION.to_string(),
        clauses: BTreeMap::new(),
        client_data_hash,
        template_hash: edit_report
            .get("base_sha256")
            .and_then(Value::as_str)
            .map(str::to_string),
        document_hash: Some(candidate_hash.clone()),
        agent: Some(AgentProvenance {
            command: result.agent.command,
            model: result.agent.model,
            prompt_hash: result.agent.prompt_sha256,
            proposal_path: provenance_dir
                .join("verified-edit-report.json")
                .to_string_lossy()
                .to_string(),
            draft_spec_path: Some(
                provenance_dir
                    .join("edits.json")
                    .to_string_lossy()
                    .to_string(),
            ),
            draft_spec_hash: Some(crate::provenance::sha256_hex(
                &fs::read(edit_script).map_err(|error| error.to_string())?,
            )),
            custom_clauses: Vec::new(),
            flags: flag_summary(&result.flags),
        }),
        approval: Some(ApprovalEvent {
            approved_at: now,
            method: "docx-agent-candidate".to_string(),
            approved_by,
        }),
    };
    if let Some(meta) = updated.documents.get_mut(&filename) {
        meta.modified_at = now;
        meta.provenance = Some(provenance);
    } else {
        updated.documents.insert(
            filename.clone(),
            DocumentMeta {
                template_rel_path: requirement.template_rel_path.clone(),
                created_at: now,
                modified_at: now,
                variable_names: Vec::new(),
                role_overrides: HashMap::new(),
                variable_overrides: HashMap::new(),
                client_key: requirement.client_key.clone(),
                provenance: Some(provenance),
            },
        );
    }
    if let Some(current) = updated
        .required_documents
        .iter_mut()
        .find(|document| document.id == document_id)
    {
        current.document_filename = Some(filename.clone());
        current.status = DocumentStatus::Reviewing;
    }
    crate::lily_file::atomic_write_bytes(&destination, &candidate_bytes)?;
    crate::lily_file::write_client_lily(&working_dir, &updated)?;
    Ok(filename)
}

/// Discard an unapproved candidate bundle produced by run_docx_agent.
#[tauri::command]
pub fn discard_docx_agent_candidate(candidate_path: String) -> Result<(), String> {
    let candidate = Path::new(&candidate_path);
    let output_dir = candidate
        .parent()
        .ok_or_else(|| "Candidate has no parent directory".to_string())?;
    if !output_dir.join("request.json").is_file() || !output_dir.join("draft-result.json").is_file()
    {
        return Err("Not a Lily DOCX agent candidate bundle".to_string());
    }
    fs::remove_dir_all(output_dir)
        .map_err(|error| format!("Failed to discard candidate bundle: {}", error))
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::io::Write;
    use zip::write::{SimpleFileOptions, ZipWriter};

    struct Fixture {
        root: PathBuf,
        client: PathBuf,
        candidate: PathBuf,
        candidate_hash: String,
    }

    fn write_docx(path: &Path, text: &str) {
        let file = fs::File::create(path).expect("DOCX file");
        let mut writer = ZipWriter::new(file);
        writer
            .start_file("word/document.xml", SimpleFileOptions::default())
            .expect("document entry");
        let xml = format!(
            "<?xml version=\"1.0\" encoding=\"UTF-8\" standalone=\"yes\"?><w:document xmlns:w=\"http://schemas.openxmlformats.org/wordprocessingml/2006/main\"><w:body><w:p><w:r><w:t>{}</w:t></w:r></w:p><w:sectPr/></w:body></w:document>",
            text
        );
        writer.write_all(xml.as_bytes()).expect("document XML");
        writer.finish().expect("DOCX finish");
    }

    fn fixture(label: &str) -> Fixture {
        let root = std::env::temp_dir().join(format!("lily-docx-agent-{}-{}", label, Uuid::new_v4()));
        let client = root.join("client");
        let output = root.join("candidate");
        fs::create_dir_all(&client).expect("client directory");
        fs::create_dir_all(&output).expect("candidate directory");
        let base = root.join("base.docx");
        write_docx(&base, "Template");
        let candidate = output.join("verified-candidate.docx");
        write_docx(&candidate, "Reviewed candidate");
        let candidate_hash = crate::provenance::sha256_hex(&fs::read(&candidate).expect("candidate bytes"));
        let lily = crate::lily_file::LilyFile {
            required_documents: vec![RequiredDocument {
                id: "requirement-1".to_string(),
                template_rel_path: "Will.docx".to_string(),
                status: DocumentStatus::NotStarted,
                document_filename: None,
                proposed_filename: Some("Last Will - Test.docx".to_string()),
                notes: String::new(),
                signed_artifacts: Vec::new(),
                client_key: Some("b".to_string()),
                draft_ready: true,
            }],
            ..crate::lily_file::LilyFile::default()
        };
        crate::lily_file::write_client_lily(&client.to_string_lossy(), &lily).expect("client file");
        let base_hash = crate::provenance::sha256_hex(&fs::read(&base).expect("base bytes"));
        fs::write(
            output.join("verified-edit-report.json"),
            serde_json::to_string_pretty(&serde_json::json!({
                "base_sha256": base_hash,
                "candidate_sha256": candidate_hash,
                "fidelity": {"ok": true, "errors": []}
            }))
            .expect("edit report"),
        )
        .expect("write edit report");
        fs::write(
            output.join("review.json"),
            serde_json::to_string_pretty(&serde_json::json!({
                "candidate_sha256": candidate_hash,
                "content_reviewed": true,
                "formatting_reviewed": true,
                "reviewed_pages": ["page-1.png"]
            }))
            .expect("review"),
        )
        .expect("write review");
        fs::write(output.join("edits.json"), "{\"lily_type\":\"docx-edit-script\",\"version\":1,\"edits\":[]}")
            .expect("edit script");
        fs::write(output.join("flags.json"), "[]").expect("flags");
        fs::write(output.join("summary.md"), "Reviewed page 1.").expect("summary");
        fs::write(output.join("agent-prompt.md"), "Test prompt").expect("prompt");
        let result = DocxAgentDraftResult {
            candidate: candidate.to_string_lossy().to_string(),
            edit_report: output.join("verified-edit-report.json").to_string_lossy().to_string(),
            review: output.join("review.json").to_string_lossy().to_string(),
            flags: Vec::new(),
            summary: "Reviewed page 1.".to_string(),
            layout: LayoutEvidence { images: vec!["page-1.png".to_string()] },
            candidate_sha256: candidate_hash.clone(),
            approvable: true,
            agent: AgentExecution {
                command: "fake-agent".to_string(),
                model: None,
                prompt_sha256: "prompt-hash".to_string(),
            },
        };
        fs::write(
            output.join("draft-result.json"),
            serde_json::to_string_pretty(&result).expect("draft result"),
        )
        .expect("write draft result");
        let context = RequestContext {
            working_dir: client.to_string_lossy().to_string(),
            document_id: "requirement-1".to_string(),
            template_rel_path: "Will.docx".to_string(),
            base: base.to_string_lossy().to_string(),
            proposed_filename: "Last Will - Test.docx".to_string(),
        };
        fs::write(
            output.join("request.json"),
            serde_json::to_string_pretty(&context).expect("request"),
        )
        .expect("write request");
        Fixture { root, client, candidate, candidate_hash }
    }

    #[test]
    fn approval_writes_the_reviewed_candidate_and_retains_provenance() {
        let fixture = fixture("approve");
        let filename = approve_docx_agent_candidate(
            fixture.client.to_string_lossy().to_string(),
            "requirement-1".to_string(),
            fixture.candidate.to_string_lossy().to_string(),
            Some("Attorney".to_string()),
        )
        .expect("approval");
        assert_eq!(filename, "Last Will - Test.docx");
        let destination = fixture.client.join(&filename);
        assert_eq!(fs::read(&destination).expect("approved DOCX"), fs::read(&fixture.candidate).expect("candidate"));
        let lily = crate::lily_file::read_lily_file(&fixture.client.to_string_lossy()).expect("updated client");
        assert_eq!(lily.required_documents[0].status, DocumentStatus::Reviewing);
        let meta = lily.documents.get(&filename).expect("document metadata");
        assert_eq!(meta.client_key.as_deref(), Some("b"));
        let provenance = meta.provenance.as_ref().expect("provenance");
        assert_eq!(provenance.plan_id, "docx-edit");
        assert_eq!(provenance.approval.as_ref().expect("approval").method, "docx-agent-candidate");
        let agent = provenance.agent.as_ref().expect("agent");
        assert!(Path::new(&agent.proposal_path).is_file());
        assert!(Path::new(agent.draft_spec_path.as_deref().expect("edit script")).is_file());
        let retained = dirs::data_local_dir()
            .expect("local data")
            .join("lily")
            .join("edit-provenance")
            .join(&fixture.candidate_hash);
        fs::remove_dir_all(retained).ok();
        fs::remove_dir_all(&fixture.root).ok();
    }

    #[test]
    fn approval_rejects_a_candidate_that_changed_after_review() {
        let fixture = fixture("stale");
        fs::write(&fixture.candidate, b"changed after review").expect("tamper");
        let error = approve_docx_agent_candidate(
            fixture.client.to_string_lossy().to_string(),
            "requirement-1".to_string(),
            fixture.candidate.to_string_lossy().to_string(),
            None,
        )
        .expect_err("stale candidate must fail");
        assert!(error.contains("changed after its review"));
        assert!(!fixture.client.join("Last Will - Test.docx").exists());
        fs::remove_dir_all(&fixture.root).ok();
    }
}
