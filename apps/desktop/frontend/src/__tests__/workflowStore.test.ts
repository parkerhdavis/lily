// SPDX-License-Identifier: AGPL-3.0-or-later
import { describe, expect, test } from "bun:test";
import { useWorkflowStore } from "@/stores/workflowStore";

describe("workflowStore", () => {
	test("opens on the client library", () => {
		expect(useWorkflowStore.getState().step).toBe("library");
	});
});
