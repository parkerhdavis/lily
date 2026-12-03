// SPDX-License-Identifier: AGPL-3.0-or-later
import { invoke } from "@tauri-apps/api/core";
import { open } from "@tauri-apps/plugin-dialog";
import { useActionStore } from "@/stores/actionStore";
import { useWorkflowStore } from "@/stores/workflowStore";
import type { WorkflowStep } from "@/types";
import { extractFolderName } from "@/utils/path";

const ACTIONS: Array<{ step: WorkflowStep; label: string }> = [
	{ step: "organize", label: "Organize" },
	{ step: "questionnaire", label: "Questionnaire" },
	{ step: "drafting", label: "Drafting" },
];

/** The three file actions and the client folder they all work on. */
export default function ActionNav() {
	const step = useWorkflowStore((state) => state.step);
	const setStep = useWorkflowStore((state) => state.setStep);
	const goToLibrary = useWorkflowStore((state) => state.goToLibrary);
	const folder = useActionStore((state) => state.folder);
	const setFolder = useActionStore((state) => state.setFolder);

	const chooseFolder = async () => {
		const picked = await open({ directory: true, multiple: false });
		if (typeof picked === "string") setFolder(picked);
	};

	const reveal = async () => {
		if (folder) await invoke("open_file_in_os", { filePath: folder });
	};

	return (
		<nav className="flex flex-wrap items-center gap-2 border-b border-base-300 pb-2">
			<button
				type="button"
				className="btn btn-ghost btn-sm gap-1.5"
				onClick={goToLibrary}
				title="Back to the client library"
			>
				<span aria-hidden="true">&larr;</span>
				Clients
			</button>
			<div className="h-5 w-px bg-base-300" />
			<div className="flex items-center gap-1">
				{ACTIONS.map((action) => (
					<button
						key={action.step}
						className={`btn btn-ghost btn-sm ${step === action.step ? "btn-active" : ""}`}
						onClick={() => setStep(action.step)}
					>
						{action.label}
					</button>
				))}
			</div>
			<div className="ml-auto flex min-w-0 items-center gap-2">
				<span className="truncate text-xs text-base-content/60">
					{folder ? extractFolderName(folder) : "No client folder selected"}
				</span>
				<button className="btn btn-outline btn-xs" onClick={chooseFolder}>
					Choose folder
				</button>
				{folder && (
					<button className="btn btn-ghost btn-xs" onClick={reveal}>
						Reveal
					</button>
				)}
			</div>
		</nav>
	);
}
