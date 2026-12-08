// SPDX-License-Identifier: AGPL-3.0-or-later
/**
 * Presentation for the read-only client library overview: the report contract,
 * the badge each reported state earns, and the order matters are listed in.
 *
 * The backend decides readiness. This module only names and colours what it
 * reports, and a field the report omits stays blank rather than becoming a
 * second judgement about the folder.
 */

import type { LifecycleStep, LifecycleStepId } from "@/types";
import { extractFolderName } from "@/utils/path";

export type BadgeTone = "success" | "warning" | "error" | "info" | "neutral";

export interface Badge {
	label: string;
	tone: BadgeTone;
}

export interface ClientSyncStatus {
	/** `up_to_date`, `not_applicable`, `not_checked`, `syncing`, or `error`. */
	state: string;
	ready?: boolean | null;
	status?: string | null;
	message?: string | null;
}

export interface ClientQuestionnaireStatus {
	/** `missing`, `unreadable`, `unvalidated`, `review`, or `ready`. */
	state: string;
	present?: boolean | null;
	filename?: string | null;
	review_count?: number | null;
	problem?: string | null;
}

export interface ClientEngagementStatus {
	/** `missing`, `unreadable`, `review`, or `ready`. */
	state: string;
	present?: boolean | null;
	signing_date?: string | null;
	reasons?: string[] | null;
}

export interface ClientEngagementLetterStatus {
	/** `missing` or `present`. */
	state: string;
	filename?: string | null;
	status?: string | null;
}

export interface NamingIssue {
	kind: string;
	path: string;
	message: string;
}

export interface ClientNamingReport {
	/** `ready`, `advisory`, or `review`. */
	state: string;
	structural?: NamingIssue[] | null;
	advisory?: NamingIssue[] | null;
}

export interface ClientDocumentCounts {
	required: number;
	ready: number;
	filed: number;
	blocked: number;
	/** A plain message, or the scan's `{ kind, message }` object. */
	error?: string | { kind?: string | null; message?: string | null } | null;
}

export interface ClientStatusEntry {
	path: string;
	name?: string | null;
	/** `canonical`, `legacy`, or `conflict`. */
	organization?: string | null;
	sync?: ClientSyncStatus | null;
	questionnaire?: ClientQuestionnaireStatus | null;
	engagement_letter?: ClientEngagementLetterStatus | null;
	engagement?: ClientEngagementStatus | null;
	documents?: ClientDocumentCounts | null;
	signed_count?: number | null;
	finals_count?: number | null;
	drafts_present?: number | null;
	naming?: ClientNamingReport | null;
	lifecycle?: LifecycleStep[] | null;
	/**
	 * `wait_for_sync`, `signed`, `organize`, `preparation`,
	 * `preparation_review`, `prepare`, `engagement`, `engagement_review`,
	 * `needs_roles`, `draft`, `finalize`, `signing`, `drafted`, or `review`.
	 */
	next_step?: string | null;
	message?: string | null;
}

export interface ClientStatusReport {
	root?: string | null;
	clients?: ClientStatusEntry[] | null;
	/** The `client status` scan calls its rows matters; both spellings are read. */
	matters?: ClientStatusEntry[] | null;
	/** The report sends a count; a list of names is accepted as well. */
	scanned_directories?: number | string[] | null;
	skipped_directories?: number | string[] | null;
	/** The `client status` scan's name for a skipped non-matter folder. */
	skipped_non_matters?: number | null;
}

const EMPTY_BADGE: Badge = { label: "\u2014", tone: "neutral" };

const SYNC_BADGES: Record<string, Badge> = {
	up_to_date: { label: "Up to Date", tone: "success" },
	// The `client status` scan names Dropbox's up-to-date answer `ready`.
	ready: { label: "Up to Date", tone: "success" },
	not_applicable: { label: "Not Applicable", tone: "neutral" },
	not_checked: { label: "Not Checked", tone: "neutral" },
	// The scan's name for a folder Dropbox has not reported ready.
	not_ready: { label: "Not Up to Date", tone: "warning" },
	syncing: { label: "Syncing", tone: "warning" },
	error: { label: "Error", tone: "error" },
};

const QUESTIONNAIRE_BADGES: Record<string, Badge> = {
	missing: { label: "Missing", tone: "warning" },
	unreadable: { label: "Unreadable", tone: "error" },
	unvalidated: { label: "Unvalidated", tone: "warning" },
	review: { label: "Needs Review", tone: "warning" },
	ready: { label: "Ready", tone: "success" },
};

const ENGAGEMENT_BADGES: Record<string, Badge> = {
	missing: { label: "Missing", tone: "warning" },
	unreadable: { label: "Unreadable", tone: "error" },
	review: { label: "Needs Review", tone: "warning" },
	ready: { label: "Ready", tone: "success" },
};

const ORGANIZATION_BADGES: Record<string, Badge> = {
	canonical: { label: "Canonical", tone: "neutral" },
	legacy: { label: "Legacy", tone: "warning" },
	conflict: { label: "Conflict", tone: "error" },
};

const NEXT_STEP_BADGES: Record<string, Badge> = {
	wait_for_sync: { label: "Waiting for Sync", tone: "warning" },
	signed: { label: "Signed", tone: "neutral" },
	organize: { label: "Organize Folder", tone: "info" },
	preparation: { label: "Build Questionnaire", tone: "info" },
	preparation_review: { label: "Review Questionnaire", tone: "warning" },
	prepare: { label: "Prepare Letter", tone: "info" },
	engagement: { label: "Read Engagement", tone: "info" },
	engagement_review: { label: "Review Engagement", tone: "warning" },
	needs_roles: { label: "Assign Roles", tone: "warning" },
	draft: { label: "Draft Documents", tone: "info" },
	finalize: { label: "Finalize PDFs", tone: "info" },
	signing: { label: "Collect Signatures", tone: "info" },
	drafted: { label: "Drafted", tone: "neutral" },
	review: { label: "Review Drafts", tone: "warning" },
};

/** The next steps that mean the matter is not waiting on the attorney. */
const SETTLED_STEPS = new Set(["signed", "drafted"]);

const BADGE_CLASSES: Record<BadgeTone, string> = {
	success: "badge-success",
	warning: "badge-warning",
	error: "badge-error",
	info: "badge-info",
	neutral: "badge-ghost",
};

/** Title case a state the backend added after this build was written. */
function stateLabel(state: string): string {
	return state
		.split(/[_\s-]+/)
		.filter(Boolean)
		.map((word) => word.charAt(0).toUpperCase() + word.slice(1))
		.join(" ");
}

function badgeFor(
	states: Record<string, Badge>,
	state: string | null | undefined,
	toneWhenUnknown: BadgeTone,
): Badge {
	if (!state) return EMPTY_BADGE;
	return states[state] ?? { label: stateLabel(state), tone: toneWhenUnknown };
}

/**
 * The Dropbox badge. Only the up-to-date answer is green, whether the report
 * spells it `up_to_date` or the scan's `ready`; a folder Dropbox does not
 * manage, or one nobody has asked about, is neutral rather than ready.
 */
export function syncBadge(state: string | null | undefined): Badge {
	return badgeFor(SYNC_BADGES, state, "warning");
}

export function questionnaireBadge(state: string | null | undefined): Badge {
	return badgeFor(QUESTIONNAIRE_BADGES, state, "warning");
}

export function engagementBadge(state: string | null | undefined): Badge {
	return badgeFor(ENGAGEMENT_BADGES, state, "warning");
}

export function organizationBadge(
	organization: string | null | undefined,
): Badge {
	return badgeFor(ORGANIZATION_BADGES, organization, "warning");
}

export function nextStepBadge(step: string | null | undefined): Badge {
	return badgeFor(NEXT_STEP_BADGES, step, "info");
}

/** The lifecycle step whose action the scan's next step names. */
export function lifecycleStageForStep(
	step: string | null | undefined,
): LifecycleStepId {
	switch (step) {
		case "organize":
			return "source";
		case "preparation":
		case "preparation_review":
		case "prepare":
			return "preparation";
		case "engagement":
		case "engagement_review":
			return "engagement";
		case "draft":
		case "needs_roles":
		case "drafted":
		case "review":
			return "drafts";
		case "finalize":
			return "finals";
		case "signing":
		case "signed":
			return "signed";
		default:
			return "source";
	}
}

/** The daisyUI class a badge tone renders with. */
export function badgeClassName(tone: BadgeTone): string {
	return BADGE_CLASSES[tone];
}

/** The name to show for a matter, falling back to its folder name. */
export function clientName(client: ClientStatusEntry): string {
	const name = typeof client.name === "string" ? client.name.trim() : "";
	return name || extractFolderName(client.path);
}

/** A scan or skip count, whether the report sends a number or a list. */
export function countEntries(
	value: number | string[] | null | undefined,
): number | undefined {
	if (value === null || value === undefined) return undefined;
	return Array.isArray(value) ? value.length : value;
}

/** The report's rows, under the desktop or the `client status` spelling. */
export function reportClients(
	report: ClientStatusReport | null | undefined,
): ClientStatusEntry[] {
	if (!report) return [];
	return report.clients ?? report.matters ?? [];
}

/** How many non-matter folders the scan skipped, under either spelling. */
export function reportSkipped(
	report: ClientStatusReport | null | undefined,
): number | undefined {
	if (!report) return undefined;
	return countEntries(report.skipped_directories ?? report.skipped_non_matters);
}

/** The document plan's error as one line of text, in either shape. */
export function documentErrorText(
	documents: ClientDocumentCounts | null | undefined,
): string | null {
	const error = documents?.error;
	if (!error) return null;
	if (typeof error === "string") return error.trim() || null;
	const message = typeof error.message === "string" ? error.message.trim() : "";
	return message || null;
}

/** The filed-versus-required line for the table cell. */
export function documentSummary(
	documents: ClientDocumentCounts | null | undefined,
): string {
	if (!documents) return EMPTY_BADGE.label;
	// A plan that failed to read has no counts to report, even when its empty
	// shape says zero documents were required.
	if (documents.error) return EMPTY_BADGE.label;
	const required = documents.required ?? 0;
	const filed = documents.filed ?? 0;
	if (required === 0) return "None required";
	return `${filed} of ${required} filed`;
}

/** Whether the matter is past the point of attorney action. */
export function isSettledNextStep(step: string | null | undefined): boolean {
	return step ? SETTLED_STEPS.has(step) : false;
}

/**
 * Order matters for the overview: anything waiting on Dropbox first, then the
 * matters that need work, then the ones that are signed or drafted. Names sort
 * case-insensitively inside each group.
 */
export function sortClients(clients: ClientStatusEntry[]): ClientStatusEntry[] {
	const group = (client: ClientStatusEntry): number => {
		if (client.next_step === "wait_for_sync") return 0;
		return isSettledNextStep(client.next_step) ? 2 : 1;
	};
	return [...clients].sort((a, b) => {
		const byGroup = group(a) - group(b);
		if (byGroup !== 0) return byGroup;
		return clientName(a).localeCompare(clientName(b), undefined, {
			sensitivity: "base",
			numeric: true,
		});
	});
}
