// SPDX-License-Identifier: AGPL-3.0-or-later
import { useWorkflowStore } from "@/stores/workflowStore";
import type { WorkflowStep } from "@/types";

const ACTIONS: Array<{ step: WorkflowStep; label: string }> = [
	{ step: "draft", label: "Draft" },
	{ step: "questionnaire", label: "Questionnaire" },
	{ step: "tidy", label: "Tidy" },
];

/** The three file actions, as tabs across the top of each one. */
export default function ActionNav() {
	const step = useWorkflowStore((state) => state.step);
	const setStep = useWorkflowStore((state) => state.setStep);
	return (
		<nav className="flex items-center gap-1 border-b border-base-300 pb-2">
			{ACTIONS.map((action) => (
				<button
					key={action.step}
					className={`btn btn-ghost btn-sm ${step === action.step ? "btn-active" : ""}`}
					onClick={() => setStep(action.step)}
				>
					{action.label}
				</button>
			))}
		</nav>
	);
}
