// SPDX-License-Identifier: AGPL-3.0-or-later
export type DocumentStatus =
	| "not_started"
	| "drafting"
	| "reviewing"
	| "complete"
	| "executed";

export interface RequiredDocument {
	id: string;
	template_rel_path: string;
	status: DocumentStatus;
	document_filename: string | null;
	notes: string;
	/** Signed copies attached to this requirement, newest last. */
	signed_artifacts?: SignedArtifact[];
	/** The filename the import proposes before the document is drafted. */
	proposed_filename?: string | null;
	/** Which client this document belongs to: "a", "b", or null for joint. */
	client_key?: string | null;
	/** False when the document is proposed but not yet draft-ready. */
	draft_ready?: boolean;
}

/** A signed PDF stored in the client folder. */
export interface SignedArtifact {
	filename: string;
	attached_at: string;
	sha256: string;
	size: number;
}

export interface ClientSummary {
	directory: string;
	client_name: string;
	total_documents: number;
	required_documents: RequiredDocumentSummary[];
	contacts_count: number;
	has_questionnaire: boolean;
}

/** A non-template file the library keeps for reference. */
export interface ReferenceDocument {
	name: string;
	rel_path: string;
}

export interface RequiredDocumentSummary {
	template_rel_path: string;
	status: DocumentStatus;
	document_filename: string | null;
}

export interface ClientTreeNode {
	name: string;
	path: string;
	is_client: boolean;
	client_summary: ClientSummary | null;
	children: ClientTreeNode[];
}

export interface AppSettings {
	templates_dir: string | null;
	window_width: number | null;
	window_height: number | null;
	theme: string | null;
	zoom: number | null;
	footer_size: string | null;
	attorney_name: string | null;
	autosave: boolean | null;
	client_library_dirs: string[];
	dropbox_root: string | null;
	agent_command: string | null;
	agent_model: string | null;
	agent_repo_dir: string | null;
	ollama_api_key: string | null;
}

export type WorkflowStep = "library" | "client" | "app-settings";

/** One step of a client's lifecycle, reported by `client lifecycle`. */
export type LifecycleStepId =
	| "setup"
	| "questionnaire"
	| "engagement"
	| "drafts"
	| "signings";

export interface LifecycleStep {
	id: LifecycleStepId;
	folder: string;
	label: string;
	/** The one operation that advances this step. */
	action: string;
	purpose: string;
	state: string;
	detail: string;
}

/** A per-document override for a contact role. */
export interface RoleOverride {
	/** The contact ID for this override, or null for custom manual values. */
	contact_id: string | null;
	/** The specific variable values for this override. */
	values: Record<string, string>;
}

/** What produced a generated draft. */
export interface DraftProvenance {
	generated_at: string;
	plan_id: string;
	plan_version: number;
	renderer_version: string;
	clauses?: Record<string, number>;
	client_data_hash: string;
	template_hash?: string | null;
	document_hash?: string | null;
	agent?: AgentProvenance | null;
	approval?: ApprovalEvent | null;
}

/** The drafting agent invocation behind a proposal. */
export interface AgentProvenance {
	command: string;
	model?: string | null;
	prompt_hash: string;
	proposal_path: string;
	draft_spec_path?: string | null;
	draft_spec_hash?: string | null;
	custom_clauses?: string[];
	flags: FlagSummary;
}

/** Counts of the agent's flags by severity. */
export interface FlagSummary {
	total: number;
	gaps: number;
	warnings: number;
	info: number;
}

/** The attorney's approval of a candidate. */
export interface ApprovalEvent {
	approved_at: string;
	method: string;
	approved_by?: string | null;
}

/** Metadata for a single document tracked in the .lily project file. */
export interface DocumentMeta {
	template_rel_path: string;
	created_at: string;
	modified_at: string;
	/** Display names of variables this document uses. Recorded when the
	 *  template is first processed so the variable list survives after
	 *  placeholders are replaced with real values in the docx. */
	variable_names: string[];
	/** Per-document role overrides (roles that diverge from the client data). */
	role_overrides: Record<string, RoleOverride>;
	/** Per-document variable overrides (variables that diverge from client-level values). */
	variable_overrides: Record<string, string>;
	/** Which client this document belongs to in a joint matter. */
	client_key?: string | null;
	/** What produced the current draft. */
	provenance?: DraftProvenance | null;
}

/** Predefined relationship options for the contact dropdown. */
export const RELATIONSHIP_OPTIONS = [
	"Spouse",
	"Child",
	"Sibling",
	"Parent",
	"Niece/Nephew",
	"Aunt/Uncle",
	"Cousin",
	"Friend",
	"Other",
] as const;

/** A contact associated with a client (family member, agent, trustee, etc.). */
export interface Contact {
	id: string;
	full_name: string;
	first_name: string;
	middle_name: string;
	last_name: string;
	relationship: string;
	other_relationship: string;
	phone: string;
	email: string;
	address: string;
	city: string;
	state: string;
	zip: string;
	is_minor: boolean;
	preferred_name?: string;
	other_names?: string;
	date_of_birth?: string;
	roster_number?: number | null;
}

/** One person or a shared group in an ordered role assignment. */
export interface RoleAssignment {
	/** One contact is a single assignment; several contacts serve together. */
	contact_ids: string[];
	/** Manual values for this assignment, keyed by contact property name. */
	values?: Record<string, string>;
}

/** Maps a role (e.g., "Healthcare POA Agent") to a contact and defines which
 *  variables auto-fill from which contact properties. */
export interface ContactBinding {
	/** The contact ID bound to this role, or null for manual ("Other") entry. */
	contact_id: string | null;
	/** Map from variable display name to contact property key. */
	variable_mappings: Record<string, string>;
	/** For "contact-list" roles: the ordered contact IDs aggregated into one
	 *  variable. The single `variable_mappings` entry maps the target variable
	 *  → the contact property to join (with "; "). Absent for single-contact
	 *  bindings. */
	contact_ids?: string[];
	/** Ordered assignments for a role held in succession. Each assignment is
	 *  one person or a shared group. Absent for the single-contact shape. */
	assignments?: RoleAssignment[];
}

/** Where the client stands in the engagement workflow. */
export type WorkflowStage =
	| "intake"
	| "questionnaire"
	| "engagement"
	| "signed"
	| "drafting"
	| "review"
	| "complete";

/** Who the current engagement stage is waiting on. */
export type WorkflowWaitingOn = "none" | "attorney" | "client";

/** The .lily project file stored in each client/working directory. */
export interface LilyFile {
	lily_version: number;
	/** Where the client stands in the engagement workflow. */
	workflow_stage: WorkflowStage;
	/** Who the current stage is waiting on. */
	workflow_waiting_on: WorkflowWaitingOn;
	/** Client-level variable values shared across all documents. */
	variables: Record<string, string>;
	/** Display names of conditional (ternary) variables that render as
	 *  toggles. */
	conditional_variables: string[];
	/** Map from document filename to its metadata. */
	documents: Record<string, DocumentMeta>;
	/** Contacts associated with this client. */
	contacts: Contact[];
	/** Contact-to-role bindings, keyed by role name. */
	contact_bindings: Record<string, ContactBinding>;
	/** Questionnaire notes keyed by section title. */
	questionnaire_notes: Record<string, SectionNotes>;
	/** ID of the questionnaire definition used for this client. */
	questionnaire_id: string | null;
	/** Version of the questionnaire definition when it was last applied. */
	questionnaire_version: number | null;
	/** Documents required for this client, with status tracking. */
	required_documents: RequiredDocument[];
	/** The second client in a joint matter. */
	co_client?: ClientProfile | null;
	/** The questionnaire PDF that produced this client. */
	questionnaire_pdf?: QuestionnairePdf | null;
	/** Role assignments per client in a joint matter. */
	client_roles?: Record<string, Record<string, ContactBinding>>;
	/** Estate worksheet captured from the questionnaire. */
	estate?: EstateWorksheet | null;
	/** Approved composer specifications, keyed by document filename. */
	draft_specs?: Record<string, DraftSpecRecord>;
	/** Non-persisted warnings from loading this file. */
	warnings: string[];
}

/** An approved composer specification kept with the client record. */
export interface DraftSpecRecord {
	spec: DraftSpec;
	spec_hash: string;
	approved_at: string;
	approved_by?: string | null;
}

/** The structured draft specification written by the drafting agent. */
export interface DraftSpec {
	lily_type: string;
	version: number;
	plan_id: string;
	plan_version: number;
	variables: Record<string, string>;
	contact_bindings: Record<string, ContactBinding>;
	remove_bindings?: string[];
	parameters?: Record<string, string>;
	blocks?: DraftSelection;
	clauses?: DraftSelection;
	custom_clauses?: DraftCustomClause[];
	waivers?: string[];
	explanation?: DraftExplanation[];
}

export interface DraftSelection {
	include?: string[];
	exclude?: string[];
}

/** A client-specific clause the composer placed after an anchor block. */
export interface DraftCustomClause {
	id: string;
	title?: string;
	text: string;
	placement: { after_block: string };
	source: string;
	explanation?: string;
	conflicts_with?: string[];
}

/** Why the composer made a choice, with citations to the client record. */
export interface DraftExplanation {
	change: string;
	reason: string;
	citations?: Array<{ field: string; value: string }>;
}

export interface ClientProfile {
	first_name: string;
	middle_name: string;
	last_name: string;
	other_names: string;
	preferred_name: string;
	date_of_birth: string;
	phone: string;
	email: string;
	address: string;
	city: string;
	state: string;
	zip: string;
	county: string;
}

export interface QuestionnairePdf {
	filename: string;
	sha256: string;
	imported_at: string;
	field_map_version: number;
}

export interface EstateWorksheet {
	real_property?: Record<string, string>[];
	accounts?: Record<string, string>[];
	insurance?: Record<string, string>[];
	businesses?: Record<string, string>[];
	liabilities?: Record<string, string>[];
	gifts?: Record<string, string>[];
	notes?: string;
}

export interface QuestionnairePreviewClient {
	key: string;
	first_name: string;
	middle_name: string;
	last_name: string;
	other_names: string;
	preferred_name: string;
	date_of_birth: string;
	phone: string;
	email: string;
	address: string;
	city: string;
	state: string;
	zip: string;
	county: string;
}

export interface QuestionnairePreviewPerson {
	number: number;
	full_name: string;
	first_name: string;
	middle_name: string;
	last_name: string;
	relationship: string;
	other_relationship: string;
	date_of_birth: string;
	phone: string;
	email: string;
	address: string;
	is_minor: boolean;
}

export interface QuestionnaireAssignment {
	number: number | null;
	name: string;
}

export interface QuestionnaireRole {
	key: string;
	label: string;
	assignments: QuestionnaireAssignment[];
}

export interface QuestionnairePreview {
	field_map_version: number;
	field_count: number;
	source_path: string;
	source_filename: string;
	sha256: string;
	suggested_folder_name: string;
	/** How the two clients are related: Married, Civil Union, Partners, or Other. */
	relationship: string;
	clients: QuestionnairePreviewClient[];
	people: QuestionnairePreviewPerson[];
	roles: Record<string, QuestionnaireRole>;
	household: {
		trust_name: string;
		trustees: QuestionnaireAssignment[];
		guardians: QuestionnaireAssignment[];
		children: {
			number: number;
			name: string;
			age: string;
			outright: boolean;
			in_trust: boolean;
		}[];
		tangible_recipient: string;
		distribution_summary: string;
	};
	estate: {
		real_property?: Record<string, string>[];
		accounts?: Record<string, string>[];
		insurance?: Record<string, string>[];
		businesses?: Record<string, string>[];
		liabilities?: Record<string, string>[];
		gifts?: Record<string, string>[];
		notes?: string;
	};
	required_document_count: number;
	warnings: string[];
	unknown_fields: string[];
	missing_fields: string[];
}

export interface QuestionnaireUpdateReport {
	preview: QuestionnairePreview;
	variables_added: string[];
	variables_changed: string[];
	contacts_added: number;
	contacts_updated: number;
	documents_added: number;
	documents_updated: number;
}

export interface CreatedQuestionnaireClient {
	directory: string;
	folder_name: string;
	warnings: string[];
	required_document_count: number;
}

/** Result of `copy_from_spouse_lily`: the new resolved .lily plus
 *  per-document outcomes and any non-fatal warnings. */
export interface CopyFromSpouseResult {
	lily: LilyFile;
	copied_documents: string[];
	skipped_documents: string[];
	warnings: string[];
}

/** Notes attached to a questionnaire section. */
export interface SectionNotes {
	/** Notes from/for the client (visible in client-facing tools). */
	client: string;
	/** Internal notes for the legal team (not visible to clients). */
	internal: string;
}

/** Info about a single logical variable, with case-variant grouping. */
export interface VariableInfo {
	/** Display name shown in the UI (title-case preferred).
	 *  For conditional variables, this is the label portion (before `??`). */
	display_name: string;
	/** All distinct casings found in the document for this variable. */
	variants: string[];
	/** Whether this is a conditional (ternary) variable that renders as a
	 *  checkbox. Conditional variables use `{Label ?? true_text :: false_text}`
	 *  syntax and store `"true"` / `"false"` as their value. */
	is_conditional: boolean;
}

/** Type of a variable in a template schema. */
export type VariableType = "text" | "date" | "currency" | "conditional";

/** Defines the true/false branch logic for a conditional variable. */
export interface ConditionalDef {
	/** The variable whose value controls which branch is shown. */
	controlling_variable: string;
	/** Template text for the true branch, with {VarName} references. */
	true_template: string;
	/** Template text for the false branch (often empty). */
	false_template: string;
}

/** Schema definition for a single variable in a template. */
export interface VariableSchemaEntry {
	/** The type of this variable. */
	var_type: VariableType;
	/** Default value if not provided. */
	default?: string;
	/** Help text shown to the user. */
	help?: string;
	/** Date format string (for date variables, e.g., "MM/DD/YYYY"). */
	date_format?: string;
	/** Whether this field is required. */
	required: boolean;
	/** Conditional branch logic (only for var_type "conditional").
	 *  Single-occurrence conditionals use `condition`.
	 *  Multi-occurrence conditionals (same variable, different text at
	 *  different places) use `conditions` with one entry per occurrence. */
	condition?: ConditionalDef;
	/** Multiple conditional definitions for multi-occurrence conditionals. */
	conditions?: ConditionalDef[];
	/** Contact role this variable auto-fills from. */
	contact_role?: string;
	/** Contact property this variable maps to. */
	contact_property?: string;
}

/** Schema file for a template (.lily sidecar). */
export interface VariableSchema {
	lily_type: string;
	template_filename: string;
	/** Which fill engine the template uses. Missing means the SDT engine. */
	engine?: "sdt" | "plan";
	/** Path to the document plan, relative to the templates directory. */
	plan_path?: string;
	variables: Record<string, VariableSchemaEntry>;
}

/** One slot with no value in a plan audit. */
export interface PlanAuditSlot {
	name: string;
	required: boolean;
	value: string;
}

/** One condition and the client values it reads. */
export interface PlanAuditCondition {
	where: string;
	condition: unknown;
	variables: Record<string, string | null>;
	result: boolean | null;
}

/** The data-gap view of a document plan for one client. */
export interface PlanAudit {
	plan_id: string;
	plan_version: number;
	blocks: number;
	clauses: number;
	used_slots: string[];
	declared_slots: string[];
	missing_slots: PlanAuditSlot[];
	undeclared_slots: string[];
	unused_slots: string[];
	conditions: PlanAuditCondition[];
	terms: string[];
	refs: string[];
	roles: string[];
	missing_roles: string[];
	selected_clauses: string[];
}

/** One saved version of a client document. */
export interface DocumentVersion {
	path: string;
	name: string;
	modified: string;
	size: number;
}

/** One line in a version comparison. */
export interface DocumentDiffLine {
	kind: "same" | "added" | "removed";
	text: string;
}

/** A plan rendered to a temporary candidate, with its diff against the
 *  current document. */
export interface AgentFlag {
	severity: string;
	message: string;
	path?: string | null;
}

export interface PlanCandidateReport {
	candidate_path: string;
	candidate_html: string;
	diff: DocumentDiffLine[];
	plan_id: string;
	plan_version: number;
	blocks_rendered: number;
	warnings: string[];
	flags: AgentFlag[];
	summary: string;
	proposal_path: string;
	draft_spec_path?: string | null;
	provenance?: DraftProvenance | null;
}

/** An agent-edited DOCX candidate with a verified formatting and page review. */
export interface DocxAgentCandidateReport {
	candidate_path: string;
	candidate_html: string;
	diff: DocumentDiffLine[];
	flags: AgentFlag[];
	summary: string;
	reviewed_pages: string[];
	candidate_sha256: string;
	approvable: boolean;
	document_id: string;
	proposed_filename: string;
}

/** A node in the template folder tree. */
export type TemplateTreeNode =
	| { kind: "folder"; name: string; children: TemplateTreeNode[] }
	| { kind: "file"; name: string; relPath: string };
