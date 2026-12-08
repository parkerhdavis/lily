// SPDX-License-Identifier: AGPL-3.0-or-later
import { invoke } from "@tauri-apps/api/core";
import { useCallback, useEffect, useState } from "react";
import SectionHeading from "@/components/ui/SectionHeading";
import { useActionStore } from "@/stores/actionStore";
import { useSettingsStore } from "@/stores/settingsStore";

interface FinalsDocument {
	filename: string;
	path: string;
	has_revisions: boolean;
	final_filed: boolean;
	final_path: string | null;
	problem: string | null;
}

interface FinalsOutcome {
	filename: string;
	output: string | null;
	ok: boolean;
	message: string;
}

/**
 * The finals action: accept a reviewed draft's tracked changes, render it to
 * PDF, and file the PDF in its stage. At Finals it works on `3 - Drafts` and
 * writes `4 - Finals`; at Preparation it converts the engagement letter draft
 * to a ready PDF beside it.
 */
export default function FinalizeAction({
	stage,
	stageFolder,
	reloadKey,
	onChanged,
}: {
	stage: "preparation" | "drafts";
	stageFolder: string;
	/** Changes when the source or output files change, so the list reloads. */
	reloadKey?: string;
	onChanged?: () => void;
}) {
	const folder = useActionStore((state) => state.folder);
	const { settings } = useSettingsStore();
	const [documents, setDocuments] = useState<FinalsDocument[]>([]);
	const [selected, setSelected] = useState<Set<string>>(new Set());
	const [loading, setLoading] = useState(false);
	const [running, setRunning] = useState(false);
	const [error, setError] = useState<string | null>(null);
	const [outcomes, setOutcomes] = useState<FinalsOutcome[] | null>(null);
	const preparation = stage === "preparation";

	const loadPlan = useCallback(
		async (directory: string) => {
			setLoading(true);
			setError(null);
			try {
				const result = await invoke<FinalsDocument[]>("plan_client_finals", {
					workingDir: directory,
					stage,
				});
				if (directory !== folder) return;
				setDocuments(result);
				setSelected(
					new Set(
						result
							.filter((document) => !document.final_filed && !document.problem)
							.map((document) => document.filename),
					),
				);
			} catch (failure) {
				setDocuments([]);
				setError(String(failure));
			} finally {
				setLoading(false);
			}
		},
		[folder, reloadKey, stage],
	);

	useEffect(() => {
		if (folder) void loadPlan(folder);
	}, [folder, loadPlan]);

	const toggle = (filename: string) => {
		setSelected((current) => {
			const next = new Set(current);
			if (next.has(filename)) next.delete(filename);
			else next.add(filename);
			return next;
		});
	};

	const finalize = async () => {
		if (!folder || running || selected.size === 0) return;
		setRunning(true);
		setError(null);
		setOutcomes(null);
		try {
			const result = await invoke<FinalsOutcome[]>(
				"finalize_client_documents",
				{
					workingDir: folder,
					documents: [...selected].map((filename) => ({ filename })),
					agentRepoDir: settings.agent_repo_dir,
					stage,
				},
			);
			setOutcomes(result);
			await loadPlan(folder);
			onChanged?.();
		} catch (failure) {
			setError(String(failure));
		} finally {
			setRunning(false);
		}
	};

	const revealStage = async () => {
		if (!folder) return;
		await invoke("open_file_in_os", {
			filePath: `${folder}/${stageFolder}`,
		});
	};

	const pending = documents.filter(
		(document) => !document.final_filed && !document.problem,
	);

	return (
		<div className="flex flex-col gap-6">
			{error && (
				<div className="rounded-lg border border-error/40 bg-error/10 p-3 text-sm whitespace-pre-wrap">
					{error}
				</div>
			)}

			{folder && loading && (
				<p className="text-sm text-base-content/60">Reading the drafts...</p>
			)}

			{!loading && documents.length === 0 && (
				<p className="text-sm text-base-content/60">
					{preparation
						? "No engagement letter draft is in the preparation folder yet."
						: "No Word drafts are in the drafts folder yet."}
				</p>
			)}

			{documents.length > 0 && (
				<section className="flex flex-col gap-3">
					<div className="flex items-baseline justify-between">
						<SectionHeading>
							{preparation ? "Ready Letter" : "Drafts"}
						</SectionHeading>
						<span className="text-xs text-base-content/50">
							{selected.size} of {pending.length} selected
						</span>
					</div>
					<ul className="flex flex-col divide-y divide-base-200 rounded-lg border border-base-300">
						{documents.map((document) => (
							<li
								key={document.filename}
								className="flex items-start gap-3 p-3"
							>
								<input
									type="checkbox"
									className="checkbox checkbox-sm mt-0.5"
									checked={selected.has(document.filename)}
									onChange={() => toggle(document.filename)}
									disabled={
										running || document.final_filed || !!document.problem
									}
								/>
								<div className="min-w-0 flex-1">
									<div className="flex flex-wrap items-center gap-2">
										<span className="text-sm font-medium">
											{document.filename}
										</span>
										{document.has_revisions && (
											<span className="badge badge-ghost badge-xs">
												Accepts Tracked Changes
											</span>
										)}
										{document.final_filed && (
											<span className="badge badge-success badge-xs">
												{preparation ? "Ready Letter Filed" : "Final Filed"}
											</span>
										)}
									</div>
									{document.problem ? (
										<span className="mt-1 block text-xs text-error">
											{document.problem}
										</span>
									) : (
										<span className="mt-1 block text-xs text-base-content/50">
											{document.final_filed
												? document.final_path
												: preparation
													? "The ready PDF will be written beside the letter."
													: "The final PDF will be written to the finals folder."}
										</span>
									)}
								</div>
							</li>
						))}
					</ul>
				</section>
			)}

			<div className="flex flex-wrap items-center gap-3">
				<button
					className="btn btn-primary"
					onClick={() => void finalize()}
					disabled={running || selected.size === 0}
				>
					{running
						? "Finalizing..."
						: preparation
							? selected.size === 1
								? "Create Ready Letter"
								: `Create ${selected.size} Ready Letters`
							: `Create ${selected.size} Final PDF${selected.size === 1 ? "" : "s"}`}
				</button>
				{folder && (
					<button
						className="btn btn-ghost btn-sm"
						onClick={() => void revealStage()}
					>
						{preparation ? "Open Preparation Folder" : "Open Finals Folder"}
					</button>
				)}
			</div>

			{outcomes && (
				<section className="flex flex-col gap-2">
					<SectionHeading>Results</SectionHeading>
					<ul className="flex flex-col gap-1 text-sm">
						{outcomes.map((outcome) => (
							<li key={outcome.filename} className="flex items-start gap-2">
								<span className={outcome.ok ? "text-success" : "text-error"}>
									{outcome.ok ? "✓" : "✕"}
								</span>
								<span className="min-w-0 flex-1 whitespace-pre-wrap">
									{outcome.ok
										? outcome.message
										: `${outcome.filename}\n${outcome.message}`}
								</span>
							</li>
						))}
					</ul>
				</section>
			)}
		</div>
	);
}
