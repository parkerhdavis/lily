// SPDX-License-Identifier: AGPL-3.0-or-later
import { create } from "zustand";
import type { LifecycleStepId, WorkflowStep } from "@/types";

interface WorkflowState {
	/** The screen: the client library, one client's lifecycle, or settings. */
	step: WorkflowStep;
	/** Which lifecycle step is open on the client screen. */
	clientStage: LifecycleStepId;
	setStep: (step: WorkflowStep) => void;
	openClient: (stage?: LifecycleStepId) => void;
	goToLibrary: () => void;
	goToSettings: () => void;
	setClientStage: (stage: LifecycleStepId) => void;
}

export const useWorkflowStore = create<WorkflowState>((set) => ({
	step: "library",
	clientStage: "source",
	setStep: (step) => set({ step }),
	openClient: (stage = "source") => set({ step: "client", clientStage: stage }),
	goToLibrary: () => set({ step: "library" }),
	goToSettings: () => set({ step: "app-settings" }),
	setClientStage: (stage) => set({ clientStage: stage }),
}));
