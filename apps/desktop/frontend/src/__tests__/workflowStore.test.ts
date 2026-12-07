// SPDX-License-Identifier: AGPL-3.0-or-later
import { describe, expect, test } from "bun:test";
import { useWorkflowStore } from "@/stores/workflowStore";

describe("workflowStore", () => {
	test("opens on the client library", () => {
		expect(useWorkflowStore.getState().step).toBe("library");
	});

	test("opening a client starts at the first lifecycle step", () => {
		const store = useWorkflowStore.getState();
		store.setClientStage("drafts");
		store.openClient();
		expect(useWorkflowStore.getState().step).toBe("client");
		expect(useWorkflowStore.getState().clientStage).toBe("setup");
	});

	test("settings and library are reachable from the client screen", () => {
		const store = useWorkflowStore.getState();
		store.openClient();
		store.goToSettings();
		expect(useWorkflowStore.getState().step).toBe("app-settings");
		store.goToLibrary();
		expect(useWorkflowStore.getState().step).toBe("library");
	});
});
