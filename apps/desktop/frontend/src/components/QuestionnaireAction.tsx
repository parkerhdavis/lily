// SPDX-License-Identifier: AGPL-3.0-or-later
import { invoke } from "@tauri-apps/api/core";
import { useEffect, useState } from "react";
import SectionHeading from "@/components/ui/SectionHeading";
import { useActionStore } from "@/stores/actionStore";
import { useSettingsStore } from "@/stores/settingsStore";

interface ConversionOutcome {
	status: "converted" | "needs_review" | "failed" | string;
	questionnaire: string | null;
	kind: string | null;
	report: string | null;
	answers: string | null;
	page_count: number;
	ok: boolean;
	review: string[];
	mismatches: string[];
	message: string;
}

export default function QuestionnaireAction({
	questionnaireFolder,
	onChanged,
}: {
	questionnaireFolder: string;
	onChanged?: () => void;
}) {
	const { settings } = useSettingsStore();
	const folder = useActionStore((state) => state.folder);
	const [running, setRunning] = useState(false);
	const [action, setAction] = useState<"convert" | "rebuild" | null>(null);
	const [error, setError] = useState<string | null>(null);
	const [outcome, setOutcome] = useState<ConversionOutcome | null>(null);
	const [hasAnswers, setHasAnswers] = useState(false);

	useEffect(() => {
		let live = true;
		if (!folder) {
			setHasAnswers(false);
			return;
		}
		invoke<boolean>("questionnaire_has_answers", { workingDir: folder })
			.then((exists) => {
				if (live) setHasAnswers(exists);
			})
			.catch(() => {
				if (live) setHasAnswers(false);
			});
		return () => {
			live = false;
		};
	}, [folder]);

	const runQuestionnaire = async (next: "convert" | "rebuild") => {
		if (!folder || !settings.templates_dir) return;
		setRunning(true);
		setAction(next);
		setError(null);
		setOutcome(null);
		try {
			const result =
				next === "convert"
					? await invoke<ConversionOutcome>("convert_client_questionnaire", {
							workingDir: folder,
							templatesDir: settings.templates_dir,
							agentModel: settings.agent_model,
							agentRepoDir: settings.agent_repo_dir,
							apiKey: settings.ollama_api_key,
						})
					: await invoke<ConversionOutcome>("rebuild_client_questionnaire", {
							workingDir: folder,
							templatesDir: settings.templates_dir,
							agentRepoDir: settings.agent_repo_dir,
						});
			setOutcome(result);
			if (result.answers) setHasAnswers(true);
			onChanged?.();
		} catch (failure) {
			setError(String(failure));
		} finally {
			setRunning(false);
			setAction(null);
		}
	};

	const openPath = async (path: string | null) => {
		if (!path) return;
		await invoke("open_file_in_os", { filePath: path });
	};

	const badge =
		outcome?.status === "failed"
			? { label: "failed", className: "badge-error" }
			: outcome?.ok
				? { label: "validated", className: "badge-success" }
				: { label: "needs review", className: "badge-warning" };

	return (
		<div className="flex flex-col gap-6">
			{!settings.templates_dir && (
				<p className="text-sm text-warning">
					Choose the template library in Settings first.
				</p>
			)}

			{error && (
				<div className="rounded-lg border border-error/40 bg-error/10 p-3 text-sm whitespace-pre-wrap">
					{error}
				</div>
			)}

			<div className="flex flex-col gap-3">
				<div className="flex items-center gap-3">
					{hasAnswers ? (
						<button
							className="btn btn-primary"
							onClick={() => runQuestionnaire("rebuild")}
							disabled={running || !folder || !settings.templates_dir}
						>
							{running && action === "rebuild"
								? "Rebuilding..."
								: "Rebuild from answers"}
						</button>
					) : (
						<button
							className="btn btn-primary"
							onClick={() => runQuestionnaire("convert")}
							disabled={running || !folder || !settings.templates_dir}
						>
							{running && action === "convert"
								? "Reading the questionnaire..."
								: "Build questionnaire"}
						</button>
					)}
					{folder && (
						<button
							className="btn btn-ghost btn-sm"
							onClick={() => openPath(`${folder}/${questionnaireFolder}`)}
						>
							Reveal Questionnaire Folder
						</button>
					)}
				</div>
				{hasAnswers && (
					<p className="text-sm text-base-content/60">
						Questionnaire Answers.json is the record. Edit it in the folder,
						then rebuild to regenerate the form and report.
					</p>
				)}
			</div>

			{outcome && (
				<section className="flex flex-col gap-3 rounded-lg border border-base-300 p-4">
					<div className="flex items-center gap-2">
						<SectionHeading>Conversion</SectionHeading>
						<span className={`badge badge-sm ${badge.className}`}>
							{badge.label}
						</span>
					</div>
					<p className="text-sm">{outcome.message}</p>
					{outcome.review.length > 0 && (
						<div className="flex flex-col gap-1">
							<SectionHeading>Review items</SectionHeading>
							<ul className="list-inside list-disc text-sm">
								{outcome.review.map((item, index) => (
									<li key={`${index}-${item}`}>{item}</li>
								))}
							</ul>
						</div>
					)}
					{outcome.mismatches.length > 0 && (
						<div className="flex flex-col gap-1">
							<SectionHeading>Mismatches</SectionHeading>
							<ul className="list-inside list-disc text-sm text-error">
								{outcome.mismatches.map((item, index) => (
									<li key={`${index}-${item}`}>{item}</li>
								))}
							</ul>
						</div>
					)}
					<div className="flex flex-wrap items-center gap-3">
						{outcome.report && (
							<button
								className="btn btn-outline btn-sm"
								onClick={() => openPath(outcome.report)}
							>
								Open conversion report
							</button>
						)}
						{outcome.answers && (
							<button
								className="btn btn-ghost btn-sm"
								onClick={() => openPath(outcome.answers)}
							>
								Open answers
							</button>
						)}
					</div>
				</section>
			)}
		</div>
	);
}
