// SPDX-License-Identifier: AGPL-3.0-or-later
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
