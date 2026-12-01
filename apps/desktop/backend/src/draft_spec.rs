// SPDX-License-Identifier: AGPL-3.0-or-later
#![allow(dead_code)]
//! Legacy structured draft specifications, retained for schema compatibility.
//!
//! The composer does not write a document. It proposes the client values,
//! role bindings, block and clause selections, custom clauses, waivers, and
//! an explanation. The validator checks that proposal against the plan and
//! the client record, and the renderer produces the candidate from the
//! validated result.

use crate::lily_file::{self, LilyFile};
use crate::plan::{self, Block, Clause, ContentNode, DataView, DocumentPlan};
use chrono::{DateTime, Utc};
use serde::{Deserialize, Serialize};
use serde_json::{json, Value};
use std::collections::{HashMap, HashSet};

pub const SPEC_VERSION: u32 = 1;

/// A variable the applied plan can use to exclude a block or clause without
/// colliding with a client value.
const EXCLUDED_VARIABLE: &str = "__lily_composer_excluded__";

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct DraftSpec {
    #[serde(default = "default_lily_type")]
    pub lily_type: String,
    #[serde(default = "default_version")]
    pub version: u32,
    pub plan_id: String,
    pub plan_version: u32,
    #[serde(default)]
    pub variables: HashMap<String, String>,
    #[serde(default)]
    pub contact_bindings: HashMap<String, lily_file::ContactBinding>,
    #[serde(default)]
    pub remove_bindings: Vec<String>,
    #[serde(default)]
    pub parameters: HashMap<String, String>,
    #[serde(default)]
    pub blocks: Selection,
    #[serde(default)]
    pub clauses: Selection,
    #[serde(default)]
    pub custom_clauses: Vec<CustomClause>,
    #[serde(default)]
    pub waivers: Vec<String>,
    #[serde(default)]
    pub explanation: Vec<Explanation>,
}

fn default_lily_type() -> String {
    "draft-spec".to_string()
}

fn default_version() -> u32 {
    SPEC_VERSION
}

#[derive(Debug, Clone, Default, Serialize, Deserialize)]
pub struct Selection {
    #[serde(default)]
    pub include: Vec<String>,
    #[serde(default)]
    pub exclude: Vec<String>,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct CustomClause {
    pub id: String,
    #[serde(default)]
    pub title: String,
    pub text: String,
    pub placement: Placement,
    pub source: String,
    #[serde(default)]
    pub explanation: String,
    #[serde(default)]
    pub conflicts_with: Vec<String>,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct Placement {
    pub after_block: String,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct Explanation {
    pub change: String,
    pub reason: String,
    #[serde(default)]
    pub citations: Vec<Citation>,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct Citation {
    pub field: String,
    pub value: String,
}

/// An approved specification kept with the client record, keyed by document
/// filename. The full specification preserves the custom clauses' text,
/// sources, placement, and explanation after the agent output is removed.
#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct DraftSpecRecord {
    pub spec: DraftSpec,
    pub spec_hash: String,
    pub approved_at: DateTime<Utc>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub approved_by: Option<String>,
}

#[derive(Debug, Clone, Serialize)]
pub struct DraftSpecIssue {
    pub severity: String,
    pub message: String,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub path: Option<String>,
}

#[derive(Debug, Clone, Default, Serialize)]
pub struct DraftSpecValidation {
    pub errors: Vec<DraftSpecIssue>,
    pub warnings: Vec<DraftSpecIssue>,
}

impl DraftSpecValidation {
    pub fn is_valid(&self) -> bool {
        self.errors.is_empty()
    }
}

fn error(issues: &mut Vec<DraftSpecIssue>, message: String) {
    issues.push(DraftSpecIssue {
        severity: "error".to_string(),
        message,
        path: None,
    });
}

fn warning(issues: &mut Vec<DraftSpecIssue>, message: String) {
    issues.push(DraftSpecIssue {
        severity: "warning".to_string(),
        message,
        path: None,
    });
}

/// Build the client state the composer wants the candidate rendered against.
/// Variables and parameters are written over the current values, bindings are
/// merged in, and `remove_bindings` names the roles the composer wants cleared.
pub fn build_client_from_spec(current: &LilyFile, spec: &DraftSpec) -> LilyFile {
    let mut merged = current.clone();
    for (key, value) in &spec.parameters {
        merged.variables.insert(key.clone(), value.clone());
    }
    for (key, value) in &spec.variables {
        merged.variables.insert(key.clone(), value.clone());
    }
    for (role, binding) in &spec.contact_bindings {
        merged.contact_bindings.insert(role.clone(), binding.clone());
    }
    for role in &spec.remove_bindings {
        merged.contact_bindings.remove(role);
    }
    merged
}

/// Apply the specification to a copy of the plan. Unknown IDs are collected
/// rather than silently ignored, because the caller is about to render.
pub fn apply_draft_spec(
    plan: &DocumentPlan,
    spec: &DraftSpec,
) -> Result<DocumentPlan, String> {
    let (applied, problems) = apply_draft_spec_internal(plan, spec);
    if problems.is_empty() {
        Ok(applied)
    } else {
        Err(problems.join("\n"))
    }
}

fn apply_draft_spec_internal(
    plan: &DocumentPlan,
    spec: &DraftSpec,
) -> (DocumentPlan, Vec<String>) {
    let mut applied = plan.clone();
    let mut problems = Vec::new();

    for id in &spec.blocks.exclude {
        match applied.blocks.iter_mut().find(|block| block.id == *id) {
            Some(block) => block.when = Some(excluded_condition()),
            None => problems.push(format!("Block not found: {}", id)),
        }
    }
    for id in &spec.blocks.include {
        match applied.blocks.iter_mut().find(|block| block.id == *id) {
            Some(block) => block.when = None,
            None => problems.push(format!("Block not found: {}", id)),
        }
    }
    for id in &spec.clauses.exclude {
        match applied.clauses.get_mut(id) {
            Some(clause) => clause.when = Some(excluded_condition()),
            None => problems.push(format!("Clause not found: {}", id)),
        }
    }
    for id in &spec.clauses.include {
        match applied.clauses.get_mut(id) {
            Some(clause) => clause.when = None,
            None => problems.push(format!("Clause not found: {}", id)),
        }
    }

    let anchors: HashSet<&str> = plan.blocks.iter().map(|block| block.id.as_str()).collect();
    for clause in &spec.custom_clauses {
        if !anchors.contains(clause.placement.after_block.as_str()) {
            problems.push(format!(
                "Custom clause '{}' names a missing anchor block: {}",
                clause.id, clause.placement.after_block
            ));
        }
    }

    let customs: Vec<&CustomClause> = spec.custom_clauses.iter().collect();
    let mut index = 0usize;
    while index < applied.blocks.len() {
        let anchor_id = applied.blocks[index].id.clone();
        let mut offset = 1usize;
        for clause in customs
            .iter()
            .filter(|clause| clause.placement.after_block == anchor_id)
        {
            applied
                .blocks
                .insert(index + offset, custom_block(clause));
            offset += 1;
        }
        index += offset;
    }

    (applied, problems)
}

fn excluded_condition() -> Value {
    json!({"eq": [EXCLUDED_VARIABLE, "true"]})
}

fn custom_block(clause: &CustomClause) -> Block {
    Block {
        id: format!("custom-{}", clause.id),
        kind: "paragraph".to_string(),
        style: "Normal".to_string(),
        content: custom_clause_content(&clause.text),
        when: None,
        numbering: None,
        source_paragraph: None,
        list: None,
        keep_with_next: false,
        page_break_before: false,
        keep_together: true,
        path: None,
        rows: vec![],
    }
}

fn custom_clause_content(text: &str) -> Vec<ContentNode> {
    let mut nodes = Vec::new();
    let mut rest = text;
    while let Some(open) = rest.find('{') {
        if open > 0 {
            nodes.push(ContentNode::Text {
                text: rest[..open].to_string(),
                marks: Vec::new(),
            });
        }
        let Some(relative_close) = rest[open + 1..].find('}') else {
            break;
        };
        let close = open + 1 + relative_close;
        let name = rest[open + 1..close].trim();
        if name.is_empty() {
            nodes.push(ContentNode::Text {
                text: rest[..=close].to_string(),
                marks: Vec::new(),
            });
        } else {
            nodes.push(ContentNode::Slot {
                slot: name.to_string(),
                format: None,
                marks: Vec::new(),
            });
        }
        rest = &rest[close + 1..];
    }
    if !rest.is_empty() {
        nodes.push(ContentNode::Text {
            text: rest.to_string(),
            marks: Vec::new(),
        });
    }
    if nodes.is_empty() {
        nodes.push(ContentNode::Text {
            text: text.to_string(),
            marks: Vec::new(),
        });
    }
    nodes
}

/// Validate a specification against the plan and the client record the
/// candidate will render against. Every problem is collected in one pass.
pub fn validate_draft_spec(
    plan: &DocumentPlan,
    spec: &DraftSpec,
    data: &DataView,
) -> DraftSpecValidation {
    let mut validation = DraftSpecValidation::default();
    let errors = &mut validation.errors;
    let warnings = &mut validation.warnings;

    if spec.lily_type != "draft-spec" {
        error(
            errors,
            format!("Specification type must be 'draft-spec', not '{}'", spec.lily_type),
        );
    }
    if spec.version != SPEC_VERSION {
        error(
            errors,
            format!(
                "Specification version {} is not supported (expected {})",
                spec.version, SPEC_VERSION
            ),
        );
    }
    if spec.plan_id != plan.id || spec.plan_version != plan.version {
        error(
            errors,
            format!(
                "Specification targets {} v{}, but the plan is {} v{}",
                spec.plan_id, spec.plan_version, plan.id, plan.version
            ),
        );
    }
    if spec.parameters.contains_key(EXCLUDED_VARIABLE)
        || spec.variables.contains_key(EXCLUDED_VARIABLE)
    {
        error(
            errors,
            format!("The reserved variable '{}' may not be set", EXCLUDED_VARIABLE),
        );
    }

    if spec.explanation.is_empty() && !spec.custom_clauses.is_empty() {
        warning(
            warnings,
            "The specification adds custom clauses but has no explanation".to_string(),
        );
    }
    for explanation in &spec.explanation {
        if explanation.change.trim().is_empty() || explanation.reason.trim().is_empty() {
            warning(
                warnings,
                "An explanation entry has an empty change or reason".to_string(),
            );
        }
        if explanation.citations.is_empty() {
            warning(
                warnings,
                "An explanation entry has no citations to the client's answers".to_string(),
            );
        }
        for citation in &explanation.citations {
            if citation.field.trim().is_empty() || citation.value.trim().is_empty() {
                warning(
                    warnings,
                    "A citation has an empty field or value".to_string(),
                );
            }
        }
    }

    let block_ids: HashMap<&str, &Block> = plan
        .blocks
        .iter()
        .map(|block| (block.id.as_str(), block))
        .collect();
    let clause_ids: HashSet<&str> = plan.clauses.keys().map(String::as_str).collect();
    let custom_ids: HashSet<&str> = spec
        .custom_clauses
        .iter()
        .map(|clause| clause.id.as_str())
        .collect();

    for id in &spec.blocks.include {
        if spec.blocks.exclude.contains(id) {
            error(
                errors,
                format!("Block '{}' is both included and excluded", id),
            );
        }
        match block_ids.get(id.as_str()) {
            None => error(errors, format!("Block not found: {}", id)),
            Some(block) => match condition_result(&block.when, data) {
                Ok(true) => {}
                Ok(false) => error(
                    errors,
                    format!("Block '{}' is included, but its condition is false", id),
                ),
                Err(message) => error(
                    errors,
                    format!("Block '{}' has an unevaluable condition: {}", id, message),
                ),
            },
        }
    }
    for id in &spec.blocks.exclude {
        match block_ids.get(id.as_str()) {
            None => error(errors, format!("Block not found: {}", id)),
            Some(block) => {
                if plan.required_blocks.iter().any(|required| required == id) {
                    error(
                        errors,
                        format!("Block '{}' is required and may not be excluded", id),
                    );
                }
                if is_signature_block(block) {
                    error(
                        errors,
                        format!("Block '{}' is a signature block and may not be excluded", id),
                    );
                }
                if condition_result(&block.when, data).unwrap_or(false) {
                    warning(
                        warnings,
                        format!(
                            "Block '{}' is excluded even though its condition is true",
                            id
                        ),
                    );
                }
            }
        }
    }

    for id in &spec.clauses.include {
        if spec.clauses.exclude.contains(id) {
            error(
                errors,
                format!("Clause '{}' is both included and excluded", id),
            );
        }
        match plan.clauses.get(id) {
            None => error(errors, format!("Clause not found: {}", id)),
            Some(clause) => match condition_result(&clause.when, data) {
                Ok(true) => {}
                Ok(false) => error(
                    errors,
                    format!("Clause '{}' is included, but its condition is false", id),
                ),
                Err(message) => error(
                    errors,
                    format!("Clause '{}' has an unevaluable condition: {}", id, message),
                ),
            },
        }
    }
    for id in &spec.clauses.exclude {
        match plan.clauses.get(id) {
            None => error(errors, format!("Clause not found: {}", id)),
            Some(clause) => {
                if id.to_lowercase().contains("signature") {
                    error(
                        errors,
                        format!("Clause '{}' is a signature clause and may not be excluded", id),
                    );
                }
                if condition_result(&clause.when, data).unwrap_or(false) {
                    warning(
                        warnings,
                        format!(
                            "Clause '{}' is excluded even though its condition is true",
                            id
                        ),
                    );
                }
            }
        }
    }

    let mut custom_texts: Vec<(String, String)> = Vec::new();
    for clause in &spec.custom_clauses {
        if clause.id.trim().is_empty() {
            error(errors, "A custom clause has an empty ID".to_string());
        } else if block_ids.contains_key(clause.id.as_str())
            || block_ids.contains_key(format!("custom-{}", clause.id).as_str())
            || clause_ids.contains(clause.id.as_str())
            || spec
                .custom_clauses
                .iter()
                .filter(|other| other.id == clause.id)
                .count()
                > 1
        {
            error(
                errors,
                format!("Custom clause ID collides with another ID: {}", clause.id),
            );
        }
        if clause.text.trim().is_empty() {
            error(
                errors,
                format!("Custom clause '{}' has no text", clause.id),
            );
        }
        if clause.source.trim().is_empty() {
            error(
                errors,
                format!("Custom clause '{}' has no source", clause.id),
            );
        }
        if clause.explanation.trim().is_empty() {
            warning(
                warnings,
                format!("Custom clause '{}' has no explanation", clause.id),
            );
        }
        match block_ids.get(clause.placement.after_block.as_str()) {
            None => error(
                errors,
                format!(
                    "Custom clause '{}' names a missing anchor block: {}",
                    clause.id, clause.placement.after_block
                ),
            ),
            Some(anchor) => {
                if spec
                    .blocks
                    .exclude
                    .iter()
                    .any(|id| id == &clause.placement.after_block)
                {
                    error(
                        errors,
                        format!(
                            "Custom clause '{}' is anchored to a block that is excluded",
                            clause.id
                        ),
                    );
                }
                if !condition_result(&anchor.when, data).unwrap_or(false) {
                    error(
                        errors,
                        format!(
                            "Custom clause '{}' is anchored to block '{}', whose condition is not true",
                            clause.id, clause.placement.after_block
                        ),
                    );
                }
            }
        }
        for name in placeholders(&clause.text) {
            let known = plan
                .slots
                .keys()
                .any(|slot| slot.eq_ignore_ascii_case(&name))
                || spec
                    .parameters
                    .keys()
                    .any(|parameter| parameter.eq_ignore_ascii_case(&name));
            if !known {
                error(
                    errors,
                    format!(
                        "Custom clause '{}' uses '{{{}}}', which is neither a declared slot nor a parameter",
                        clause.id, name
                    ),
                );
            }
        }
        let normalized = normalize_text(&plain_text(&custom_clause_content(&clause.text)));
        for (id, standard) in &plan.clauses {
            if normalize_text(&clause_plain_text(standard)) == normalized {
                error(
                    errors,
                    format!(
                        "Custom clause '{}' duplicates standard clause '{}'",
                        clause.id, id
                    ),
                );
            }
        }
        if let Some((other, _)) = custom_texts
            .iter()
            .find(|(_, text)| text == &normalized)
        {
            error(
                errors,
                format!(
                    "Custom clause '{}' duplicates custom clause '{}'",
                    clause.id, other
                ),
            );
        }
        custom_texts.push((clause.id.clone(), normalized));
    }

    let (applied, apply_problems) = apply_draft_spec_internal(plan, spec);
    for problem in apply_problems {
        if !errors.iter().any(|issue| issue.message == problem) {
            error(errors, problem);
        }
    }

    let expanded = plan::inline_excerpts(&applied, data).unwrap_or_else(|message| {
        warning(
            warnings,
            format!("Excerpts could not be expanded for validation: {}", message),
        );
        applied.clone()
    });
    let audit = plan::audit_plan(&expanded, data);

    for slot in &audit.missing_slots {
        if slot.required && !is_waived(&spec.waivers, &slot.name) {
            error(
                errors,
                format!("Required slot is empty: {}", slot.name),
            );
        }
    }
    for role in &audit.missing_roles {
        if !is_waived(&spec.waivers, role) {
            error(errors, format!("Required role has no assignment: {}", role));
        }
    }
    for waiver in &spec.waivers {
        let known = audit
            .missing_slots
            .iter()
            .any(|slot| slot.name.eq_ignore_ascii_case(waiver))
            || audit
                .missing_roles
                .iter()
                .any(|role| role.eq_ignore_ascii_case(waiver));
        if !known {
            warning(
                warnings,
                format!("Waiver names '{}', which is not a missing slot or role", waiver),
            );
        }
    }
    for term in &audit.terms {
        if !expanded.terms.contains_key(term) {
            error(errors, format!("Unknown defined term: {}", term));
        }
    }
    let applied_blocks: HashSet<&str> =
        applied.blocks.iter().map(|block| block.id.as_str()).collect();
    for target in &audit.refs {
        if !applied_blocks.contains(target.as_str()) {
            error(
                errors,
                format!("Cross-reference target does not resolve: {}", target),
            );
        }
    }

    let selected: HashSet<&str> = audit
        .selected_clauses
        .iter()
        .map(String::as_str)
        .collect();
    for pair in &plan.clause_conflicts {
        if pair.len() == 2
            && selected.contains(pair[0].as_str())
            && selected.contains(pair[1].as_str())
        {
            error(
                errors,
                format!(
                    "Conflicting clauses are both selected: {} and {}",
                    pair[0], pair[1]
                ),
            );
        }
    }
    for clause in &spec.custom_clauses {
        for target in &clause.conflicts_with {
            if selected.contains(target.as_str()) || custom_ids.contains(target.as_str()) {
                error(
                    errors,
                    format!(
                        "Custom clause '{}' conflicts with selected clause '{}'",
                        clause.id, target
                    ),
                );
            }
        }
    }

    validation
}

fn condition_result(condition: &Option<Value>, data: &DataView) -> Result<bool, String> {
    match condition {
        Some(condition) => plan::eval_condition(condition, data),
        None => Ok(true),
    }
}

fn is_waived(waivers: &[String], name: &str) -> bool {
    waivers.iter().any(|waiver| waiver.eq_ignore_ascii_case(name))
}

fn placeholders(text: &str) -> Vec<String> {
    let mut names = Vec::new();
    let mut rest = text;
    while let Some(open) = rest.find('{') {
        let Some(relative_close) = rest[open + 1..].find('}') else {
            break;
        };
        let close = open + 1 + relative_close;
        let name = rest[open + 1..close].trim();
        if !name.is_empty() {
            names.push(name.to_string());
        }
        rest = &rest[close + 1..];
    }
    names
}

fn normalize_text(text: &str) -> String {
    text.split_whitespace()
        .collect::<Vec<_>>()
        .join(" ")
        .to_lowercase()
}

fn clause_plain_text(clause: &Clause) -> String {
    plain_text(&clause.body)
}

fn plain_text(nodes: &[ContentNode]) -> String {
    let mut output = String::new();
    for node in nodes {
        match node {
            ContentNode::Text { text, .. } => output.push_str(text),
            ContentNode::Slot { slot, .. } => output.push_str(&format!("{{{}}}", slot)),
            ContentNode::Role { role, .. } => output.push_str(&format!("{{{}}}", role)),
            ContentNode::Clause { clause, .. } => output.push_str(&format!("{{{}}}", clause)),
            ContentNode::Term { term, .. } => output.push_str(&format!("{{{}}}", term)),
            ContentNode::Ref { target, .. } => output.push_str(&format!("{{{}}}", target)),
            ContentNode::Number { number } => output.push_str(&format!("{{{}}}", number)),
            ContentNode::Tab { .. } => output.push(' '),
            ContentNode::LineBreak { .. } => output.push('\n'),
        }
    }
    output
}

fn is_signature_block(block: &Block) -> bool {
    let id = block.id.to_lowercase();
    if id.contains("signature") || id.contains("notary") {
        return true;
    }
    let text = plain_text(&block.content).to_lowercase();
    text.contains("signature") || text.contains("notary")
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::plan::Slot;
    use serde_json::json;
    use std::path::PathBuf;

    fn paragraph(id: &str, text: &str, when: Option<Value>) -> Block {
        Block {
            id: id.to_string(),
            kind: "paragraph".to_string(),
            style: "Normal".to_string(),
            content: vec![ContentNode::Text {
                text: text.to_string(),
                marks: Vec::new(),
            }],
            when,
            numbering: None,
            source_paragraph: None,
            list: None,
            keep_with_next: false,
            page_break_before: false,
            keep_together: false,
            path: None,
            rows: vec![],
        }
    }

    fn test_plan() -> DocumentPlan {
        let mut clauses = HashMap::new();
        clauses.insert(
            "optional-clause".to_string(),
            Clause {
                id: "optional-clause".to_string(),
                version: 1,
                title: "Optional".to_string(),
                body: vec![ContentNode::Text {
                    text: "The optional clause.".to_string(),
                    marks: Vec::new(),
                }],
                when: Some(json!({"eq": ["Has Spouse", true]})),
            },
        );
        clauses.insert(
            "other-clause".to_string(),
            Clause {
                id: "other-clause".to_string(),
                version: 1,
                title: "Other".to_string(),
                body: vec![ContentNode::Text {
                    text: "The other clause.".to_string(),
                    marks: Vec::new(),
                }],
                when: None,
            },
        );
        let mut slots = HashMap::new();
        slots.insert(
            "Client Full Name".to_string(),
            Slot {
                label: "Client Full Name".to_string(),
                slot_type: "text".to_string(),
                required: true,
                format: None,
                source: None,
            },
        );
        DocumentPlan {
            lily_type: "document-plan".to_string(),
            id: "test-plan".to_string(),
            version: 1,
            title: String::new(),
            layout: String::new(),
            blocks: vec![
                Block {
                    content: vec![ContentNode::Slot {
                        slot: "Client Full Name".to_string(),
                        format: None,
                        marks: Vec::new(),
                    }],
                    ..paragraph("body", "", None)
                },
                Block {
                    content: vec![ContentNode::Clause {
                        clause: "optional-clause".to_string(),
                        when: None,
                    }],
                    ..paragraph("optional-block", "", None)
                },
                Block {
                    content: vec![ContentNode::Clause {
                        clause: "other-clause".to_string(),
                        when: None,
                    }],
                    ..paragraph("other-block", "", None)
                },
                paragraph(
                    "single-only",
                    "Single",
                    Some(json!({"eq": ["Has Spouse", false]})),
                ),
                paragraph("signature", "Signature", None),
            ],
            clauses,
            slots,
            terms: HashMap::new(),
            lists: HashMap::new(),
            required_blocks: vec!["body".to_string(), "signature".to_string()],
            clause_conflicts: Vec::new(),
            metadata: None,
            base_dir: PathBuf::new(),
        }
    }

    fn view() -> DataView {
        let mut data = DataView::default();
        data.variables
            .insert("Client Full Name".to_string(), "Jane Doe".to_string());
        data.facts.insert("Has Spouse".to_string(), true);
        data
    }

    fn test_spec() -> DraftSpec {
        DraftSpec {
            lily_type: "draft-spec".to_string(),
            version: SPEC_VERSION,
            plan_id: "test-plan".to_string(),
            plan_version: 1,
            variables: HashMap::new(),
            contact_bindings: HashMap::new(),
            remove_bindings: Vec::new(),
            parameters: HashMap::new(),
            blocks: Selection::default(),
            clauses: Selection::default(),
            custom_clauses: Vec::new(),
            waivers: Vec::new(),
            explanation: Vec::new(),
        }
    }

    #[test]
    fn builds_the_client_from_the_spec() {
        let mut current = LilyFile::default();
        current
            .variables
            .insert("Client County".to_string(), "Denver".to_string());
        let mut spec = test_spec();
        spec.parameters
            .insert("Distribution Age".to_string(), "30".to_string());
        spec.variables
            .insert("Client County".to_string(), "Arapahoe".to_string());
        let merged = build_client_from_spec(&current, &spec);
        assert_eq!(merged.variables["Client County"], "Arapahoe");
        assert_eq!(merged.variables["Distribution Age"], "30");

        current.contact_bindings.insert(
            "Guardian".to_string(),
            lily_file::ContactBinding {
                contact_id: None,
                variable_mappings: HashMap::new(),
                contact_ids: None,
                assignments: None,
            },
        );
        let mut removing = test_spec();
        removing.remove_bindings.push("Guardian".to_string());
        let merged = build_client_from_spec(&current, &removing);
        assert!(!merged.contact_bindings.contains_key("Guardian"));
    }

    #[test]
    fn validates_a_clean_spec() {
        let validation = validate_draft_spec(&test_plan(), &test_spec(), &view());
        assert!(validation.is_valid(), "{:?}", validation.errors);
    }

    #[test]
    fn reports_a_missing_required_slot_and_honors_a_waiver() {
        let data = DataView::default();
        let validation = validate_draft_spec(&test_plan(), &test_spec(), &data);
        assert!(validation
            .errors
            .iter()
            .any(|issue| issue.message.contains("Client Full Name")));

        let mut waived = test_spec();
        waived.waivers.push("Client Full Name".to_string());
        let validation = validate_draft_spec(&test_plan(), &waived, &data);
        assert!(validation.is_valid(), "{:?}", validation.errors);
    }

    #[test]
    fn rejects_unknown_and_inactive_selections() {
        let mut spec = test_spec();
        spec.blocks.include = vec!["missing-block".to_string(), "single-only".to_string()];
        spec.blocks.exclude = vec!["signed".to_string()];
        let validation = validate_draft_spec(&test_plan(), &spec, &view());
        assert!(validation
            .errors
            .iter()
            .any(|issue| issue.message.contains("missing-block")));
        assert!(validation
            .errors
            .iter()
            .any(|issue| issue.message.contains("single-only")));
        assert!(validation
            .errors
            .iter()
            .any(|issue| issue.message.contains("signed")));

        let mut excluded = test_spec();
        excluded.blocks.exclude = vec!["body".to_string(), "signature".to_string()];
        let validation = validate_draft_spec(&test_plan(), &excluded, &view());
        assert!(validation
            .errors
            .iter()
            .any(|issue| issue.message.contains("required")));
        assert!(validation
            .errors
            .iter()
            .any(|issue| issue.message.contains("signature block")));
    }

    #[test]
    fn applies_selections_and_inserts_a_custom_clause() {
        let mut spec = test_spec();
        spec.blocks.include = vec!["optional-block".to_string()];
        spec.blocks.exclude = vec!["signature".to_string()];
        spec.custom_clauses.push(CustomClause {
            id: "gift".to_string(),
            title: "Gift".to_string(),
            text: "Gift to {Client Full Name}.".to_string(),
            placement: Placement {
                after_block: "body".to_string(),
            },
            source: "Client answer".to_string(),
            explanation: "The plan has no gift clause.".to_string(),
            conflicts_with: Vec::new(),
        });
        let applied = apply_draft_spec(&test_plan(), &spec).expect("apply");
        let optional = applied
            .blocks
            .iter()
            .find(|block| block.id == "optional-block")
            .expect("optional block");
        assert!(optional.when.is_none());
        let signature = applied
            .blocks
            .iter()
            .find(|block| block.id == "signature")
            .expect("signature block");
        assert_eq!(
            signature.when.as_ref().and_then(|when| plan::eval_condition(when, &view()).ok()),
            Some(false)
        );
        let custom = applied
            .blocks
            .iter()
            .find(|block| block.id == "custom-gift")
            .expect("custom block");
        assert!(matches!(
            custom.content.first(),
            Some(ContentNode::Text { text, .. }) if text == "Gift to "
        ));
        assert!(matches!(
            custom.content.get(1),
            Some(ContentNode::Slot { slot, .. }) if slot == "Client Full Name"
        ));
        let body_index = applied
            .blocks
            .iter()
            .position(|block| block.id == "body")
            .expect("body index");
        assert_eq!(applied.blocks[body_index + 1].id, "custom-gift");
    }

    #[test]
    fn rejects_conflicts_duplicates_and_unknown_placeholders() {
        let mut spec = test_spec();
        spec.custom_clauses.push(CustomClause {
            id: "copy".to_string(),
            title: "Copy".to_string(),
            text: "The optional clause.".to_string(),
            placement: Placement {
                after_block: "body".to_string(),
            },
            source: "Client answer".to_string(),
            explanation: "Copied".to_string(),
            conflicts_with: vec!["other-clause".to_string()],
        });
        let mut plan = test_plan();
        plan.clause_conflicts = vec![vec![
            "optional-clause".to_string(),
            "other-clause".to_string(),
        ]];
        let validation = validate_draft_spec(&plan, &spec, &view());
        assert!(validation
            .errors
            .iter()
            .any(|issue| issue.message.contains("duplicates standard clause")));
        assert!(validation
            .errors
            .iter()
            .any(|issue| issue.message.contains("conflicts with selected clause")));
        assert!(validation
            .errors
            .iter()
            .any(|issue| issue.message.contains("Conflicting clauses are both selected")));

        let mut placeholders = test_spec();
        placeholders.custom_clauses.push(CustomClause {
            id: "placeholder".to_string(),
            title: "Placeholder".to_string(),
            text: "Gift to {Missing}.".to_string(),
            placement: Placement {
                after_block: "body".to_string(),
            },
            source: "Client answer".to_string(),
            explanation: "Testing a placeholder.".to_string(),
            conflicts_with: Vec::new(),
        });
        let validation = validate_draft_spec(&test_plan(), &placeholders, &view());
        assert!(validation
            .errors
            .iter()
            .any(|issue| issue.message.contains("{Missing}")));
    }
}
