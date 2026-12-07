// SPDX-License-Identifier: AGPL-3.0-or-later
import { describe, expect, test } from "bun:test";
import {
	badgeClassName,
	type ClientStatusEntry,
	clientName,
	countEntries,
	documentErrorText,
	documentSummary,
	engagementBadge,
	isSettledNextStep,
	lifecycleStageForStep,
	nextStepBadge,
	organizationBadge,
	questionnaireBadge,
	reportClients,
	reportSkipped,
	sortClients,
	syncBadge,
} from "@/utils/clientStatus";

function matter(overrides: Partial<ClientStatusEntry>): ClientStatusEntry {
	return {
		path: "/library/Doe, Jane",
		name: "Doe, Jane",
		organization: "canonical",
		...overrides,
	};
}

describe("client library report contract", () => {
	const client: ClientStatusEntry = {
		path: "/library/Doe, Jane",
		name: "Doe, Jane",
		organization: "canonical",
		sync: {
			state: "up_to_date",
			ready: true,
			status: "up to date",
			message: null,
		},
		questionnaire: {
			state: "ready",
			present: true,
			review_count: 0,
			problem: null,
		},
		engagement: {
			state: "ready",
			present: true,
			signing_date: "2026-03-14",
			reasons: [],
		},
		documents: { required: 5, ready: 2, filed: 3, blocked: 0, error: null },
		signed_count: 1,
		next_step: "draft",
		message: "Three documents are filed; two are ready to draft.",
	};

	test("names each reported state", () => {
		expect(syncBadge(client.sync?.state)).toEqual({
			label: "Up to Date",
			tone: "success",
		});
		expect(questionnaireBadge(client.questionnaire?.state)).toEqual({
			label: "Ready",
			tone: "success",
		});
		expect(questionnaireBadge("unreadable")).toEqual({
			label: "Unreadable",
			tone: "error",
		});
		expect(engagementBadge(client.engagement?.state)).toEqual({
			label: "Ready",
			tone: "success",
		});
		expect(organizationBadge(client.organization)).toEqual({
			label: "Canonical",
			tone: "neutral",
		});
		expect(nextStepBadge(client.next_step)).toEqual({
			label: "Draft Documents",
			tone: "info",
		});
	});

	test("summarises document counts", () => {
		expect(documentSummary(client.documents)).toBe("3 of 5 filed");
		expect(
			documentSummary({ required: 0, ready: 0, filed: 0, blocked: 0 }),
		).toBe("None required");
		expect(documentSummary(null)).toBe("\u2014");
	});

	test("keeps a failed plan unknown instead of reporting None required", () => {
		const empty = { required: 0, ready: 0, filed: 0, blocked: 0 };
		expect(
			documentSummary({
				...empty,
				error: { kind: "record", message: "The record could not be read." },
			}),
		).toBe("\u2014");
		expect(
			documentSummary({ ...empty, error: "The plan could not be staged." }),
		).toBe("\u2014");
		expect(
			documentSummary({
				required: 5,
				ready: 2,
				filed: 3,
				blocked: 0,
				error: { kind: "record", message: "The record could not be read." },
			}),
		).toBe("\u2014");
		expect(documentSummary({ ...empty, error: null })).toBe("None required");
	});

	test("counts a scan or skip list as well as a number", () => {
		expect(countEntries(7)).toBe(7);
		expect(countEntries(["a", "b"])).toBe(2);
		expect(countEntries(undefined)).toBeUndefined();
		expect(countEntries(null)).toBeUndefined();
	});

	test("reads both report row and skip spellings", () => {
		const scan = {
			root: "/library",
			scanned_directories: 9,
			skipped_non_matters: 2,
			matters: [matter({ name: "Doe, Jane" })],
		};
		expect(reportClients(scan)).toHaveLength(1);
		expect(reportSkipped(scan)).toBe(2);
		expect(
			reportClients({
				root: "/library",
				scanned_directories: 4,
				skipped_directories: 1,
				clients: [matter({ name: "Doe, Jane" })],
			}),
		).toHaveLength(1);
		expect(reportClients(null)).toEqual([]);
		expect(reportSkipped(null)).toBeUndefined();
	});

	test("reads a document error in either shape", () => {
		expect(
			documentErrorText({
				required: 0,
				ready: 0,
				filed: 0,
				blocked: 0,
				error: "The plan could not be staged.",
			}),
		).toBe("The plan could not be staged.");
		expect(
			documentErrorText({
				required: 0,
				ready: 0,
				filed: 0,
				blocked: 0,
				error: { kind: "record", message: "The record could not be read." },
			}),
		).toBe("The record could not be read.");
		expect(
			documentErrorText({ required: 0, ready: 0, filed: 0, blocked: 0 }),
		).toBeNull();
	});
});

describe("sync badges", () => {
	test("keeps an unmanaged or unchecked folder neutral", () => {
		for (const state of ["not_applicable", "not_checked"]) {
			const badge = syncBadge(state);
			expect(badge.tone).toBe("neutral");
			expect(badgeClassName(badge.tone)).toBe("badge-ghost");
			expect(badgeClassName(badge.tone)).not.toBe("badge-success");
		}
		expect(syncBadge(undefined).tone).toBe("neutral");
	});

	test("holds that are not up to date are warning or error", () => {
		expect(syncBadge("syncing").tone).toBe("warning");
		expect(syncBadge("not_ready").tone).toBe("warning");
		expect(syncBadge("error").tone).toBe("error");
	});

	test("treats the scan's ready spelling as up to date", () => {
		expect(syncBadge("ready")).toEqual({
			label: "Up to Date",
			tone: "success",
		});
	});

	test("an unknown state is never green", () => {
		const badge = syncBadge("reindexing");
		expect(badge.tone).not.toBe("success");
		expect(badge.label).toBe("Reindexing");
	});
});

describe("client ordering", () => {
	test("surfaces wait-for-sync first, then open work, then settled matters", () => {
		const clients = [
			matter({ name: "Zimmerman", next_step: "signed" }),
			matter({ name: "bravo", next_step: "preparation" }),
			matter({ name: "Young", next_step: "wait_for_sync" }),
			matter({ name: "Alpha", next_step: "draft" }),
			matter({ name: "Baker", next_step: "drafted" }),
			matter({ name: "charlie", next_step: "engagement" }),
		];

		expect(sortClients(clients).map(clientName)).toEqual([
			"Young",
			"Alpha",
			"bravo",
			"charlie",
			"Baker",
			"Zimmerman",
		]);
	});

	test("keeps wait-for-sync ahead of an alphabetically earlier matter", () => {
		const sorted = sortClients([
			matter({ name: "Aardvark", next_step: "organize" }),
			matter({ name: "Zulu", next_step: "wait_for_sync" }),
		]);
		expect(sorted.map(clientName)).toEqual(["Zulu", "Aardvark"]);
	});

	test("does not mutate the report it sorts", () => {
		const clients = [
			matter({ name: "Signed", next_step: "signed" }),
			matter({ name: "Open", next_step: "draft" }),
		];
		const before = [...clients];
		sortClients(clients);
		expect(clients).toEqual(before);
	});

	test("treats only signed and drafted as settled", () => {
		expect(isSettledNextStep("signed")).toBe(true);
		expect(isSettledNextStep("drafted")).toBe(true);
		expect(isSettledNextStep("signing")).toBe(false);
		expect(isSettledNextStep("finalize")).toBe(false);
		expect(isSettledNextStep("review")).toBe(false);
		expect(isSettledNextStep(undefined)).toBe(false);
	});

	test("opens the lifecycle step that the scan names", () => {
		expect(lifecycleStageForStep("organize")).toBe("source");
		expect(lifecycleStageForStep("preparation")).toBe("preparation");
		expect(lifecycleStageForStep("preparation_review")).toBe("preparation");
		expect(lifecycleStageForStep("prepare")).toBe("preparation");
		expect(lifecycleStageForStep("engagement")).toBe("engagement");
		expect(lifecycleStageForStep("engagement_review")).toBe("engagement");
		expect(lifecycleStageForStep("needs_roles")).toBe("drafts");
		expect(lifecycleStageForStep("draft")).toBe("drafts");
		expect(lifecycleStageForStep("drafted")).toBe("drafts");
		expect(lifecycleStageForStep("review")).toBe("drafts");
		expect(lifecycleStageForStep("finalize")).toBe("finals");
		expect(lifecycleStageForStep("signing")).toBe("signed");
		expect(lifecycleStageForStep("signed")).toBe("signed");
		expect(lifecycleStageForStep("wait_for_sync")).toBe("source");
	});
});

describe("absent optional fields", () => {
	test("falls back to the folder name and blank badges", () => {
		const bare: ClientStatusEntry = {
			path: "/library/Empty Folder",
			name: "",
			organization: null,
		};
		expect(clientName(bare)).toBe("Empty Folder");
		expect(organizationBadge(bare.organization)).toEqual({
			label: "\u2014",
			tone: "neutral",
		});
		expect(questionnaireBadge(undefined).tone).toBe("neutral");
		expect(engagementBadge(null).tone).toBe("neutral");
		expect(nextStepBadge(null)).toEqual({ label: "\u2014", tone: "neutral" });
		expect(documentSummary(undefined)).toBe("\u2014");
		expect(sortClients([bare])).toHaveLength(1);
	});
});
