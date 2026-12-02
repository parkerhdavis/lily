// SPDX-License-Identifier: AGPL-3.0-or-later
import { invoke } from "@tauri-apps/api/core";
import { open } from "@tauri-apps/plugin-dialog";
import { useState } from "react";
import ActionNav from "@/components/ActionNav";
import SectionHeading from "@/components/ui/SectionHeading";
import { useSettingsStore } from "@/stores/settingsStore";
import { extractFolderName } from "@/utils/path";

interface ConversionOutcome {
	status: "converted" | "needs_transcription" | string;
	questionnaire: string | null;
	kind: string | null;
	report: string | null;
	page_count: number;
	ok: boolean;
	review: string[];
	mismatches: string[];
	message: string;
}

export default function QuestionnaireAction() {
	const { settings, save } = useSettingsStore();
	const [folder, setFolder] = useState<string | null>(
		settings.last_working_dir ?? null,
	);
	const [running, setRunning] = useState(false);
	const [error, setError] = useState<string | null>(null);
	const [outcome, setOutcome] = useState<ConversionOutcome | null>(null);

	const chooseFolder = async () => {
		const picked = await open({ directory: true, multiple: false });
		if (typeof picked !== "string") return;
		setFolder(picked);
		setOutcome(null);
		await save({ last_working_dir: picked });
	};

	const convert = async () => {
		if (!folder) return;
		setRunning(true);
		setError(null);
		setOutcome(null);
		try {
			const result = await invoke<ConversionOutcome>(
				"convert_client_questionnaire",
				{ workingDir: folder, templatesDir: settings.templates_dir },
			);
			setOutcome(result);
		} catch (failure) {
			setError(String(failure));
		} finally {
			setRunning(false);
		}
	};

	const openReport = async () => {
		if (!outcome?.report) return;
		await invoke("open_file_in_os", { filePath: outcome.report });
	};

	return (
		<div className="h-full overflow-y-auto">
			<div className="mx-auto flex max-w-4xl flex-col gap-6 p-8">
				<ActionNav />
				<header className="flex flex-col gap-2">
					<h1 className="text-2xl font-semibold">Build a questionnaire</h1>
					<p className="text-sm text-base-content/70">
						Lily reads an old fillable questionnaire in the folder and builds
						the current Estate Planning Questionnaire from it, with a report of
						everything the new form could not hold.
					</p>
				</header>

				<section className="flex items-center gap-3">
					<button className="btn btn-outline btn-sm" onClick={chooseFolder}>
						Choose folder
					</button>
					<span className="truncate text-sm text-base-content/70">
						{folder ? extractFolderName(folder) : "No folder selected"}
					</span>
				</section>

				{!settings.templates_dir && (
					<p className="text-sm text-warning">
						Choose the template library on the Draft screen first.
					</p>
				)}

				{error && (
					<div className="rounded-lg border border-error/40 bg-error/10 p-3 text-sm whitespace-pre-wrap">
						{error}
					</div>
				)}

				<div className="flex items-center gap-3">
					<button
						className="btn btn-primary"
						onClick={convert}
						disabled={running || !folder || !settings.templates_dir}
					>
						{running
							? "Reading the old questionnaire..."
							: "Build questionnaire"}
					</button>
				</div>

				{outcome?.status === "converted" && (
					<section className="flex flex-col gap-3 rounded-lg border border-base-300 p-4">
						<div className="flex items-center gap-2">
							<SectionHeading>Conversion</SectionHeading>
							<span
								className={`badge badge-sm ${outcome.ok ? "badge-success" : "badge-warning"}`}
							>
								{outcome.ok ? "validated" : "needs review"}
							</span>
						</div>
						<p className="text-sm">{outcome.message}</p>
						{outcome.review.length > 0 && (
							<div className="flex flex-col gap-1">
								<SectionHeading>Review items</SectionHeading>
								<ul className="list-inside list-disc text-sm">
									{outcome.review.map((item) => (
										<li key={item}>{item}</li>
									))}
								</ul>
							</div>
						)}
						{outcome.mismatches.length > 0 && (
							<div className="flex flex-col gap-1">
								<SectionHeading>Mismatches</SectionHeading>
								<ul className="list-inside list-disc text-sm text-error">
									{outcome.mismatches.map((item) => (
										<li key={item}>{item}</li>
									))}
								</ul>
							</div>
						)}
						<div className="flex items-center gap-3">
							{outcome.report && (
								<button className="btn btn-outline btn-sm" onClick={openReport}>
									Open conversion report
								</button>
							)}
							{folder && (
								<button
									className="btn btn-ghost btn-sm"
									onClick={() =>
										void invoke("open_file_in_os", { filePath: folder })
									}
								>
									Reveal folder
								</button>
							)}
						</div>
					</section>
				)}

				{outcome?.status === "needs_transcription" && (
					<section className="flex flex-col gap-2 rounded-lg border border-warning/40 bg-warning/10 p-4">
						<SectionHeading>Needs transcription</SectionHeading>
						<p className="text-sm">{outcome.message}</p>
						{outcome.questionnaire && (
							<p className="truncate text-xs text-base-content/60">
								{outcome.questionnaire}
							</p>
						)}
					</section>
				)}
			</div>
		</div>
	);
}
