// SPDX-License-Identifier: AGPL-3.0-or-later
import { invoke } from "@tauri-apps/api/core";
import { listen } from "@tauri-apps/api/event";
import { open } from "@tauri-apps/plugin-dialog";
import { useCallback, useEffect, useState } from "react";
import SectionHeading from "@/components/ui/SectionHeading";
import { useActionStore } from "@/stores/actionStore";
import { useSettingsStore } from "@/stores/settingsStore";
import { extractFolderName } from "@/utils/path";

interface PlannedDocument {
	id: string;
	template_rel_path: string;
	label: string;
	filename: string;
	/** The file already in the stage, when one is filed. */
	filed_name: string | null;
	client_key: string | null;
	draft_ready: boolean;
	stage: string;
	review_filed: boolean;
}

interface DraftPlan {
	documents: PlannedDocument[];
	ready: boolean;
	signing_date: string;
	gate: string;
	review_notes: string | null;
}

interface DraftProgress {
	index: number;
	total: number;
	filename: string;
	state: "running" | "done" | "failed" | "skipped";
	message: string;
}

interface DraftOutcome {
	filename: string;
	output: string | null;
	ok: boolean;
	skipped: boolean;
	message: string;
}

export default function DraftAction({
	stageFolder,
	stage,
	reloadKey,
	onChanged,
}: {
	stageFolder: string;
	stage: "preparation" | "drafts";
	/** Changes when an earlier step's record changes, so the plan reloads. */
	reloadKey?: string;
	onChanged?: () => void;
}) {
	const { settings, save } = useSettingsStore();
	const folder = useActionStore((state) => state.folder);
	const [plan, setPlan] = useState<DraftPlan | null>(null);
	const [planFolder, setPlanFolder] = useState<string | null>(null);
	const [selected, setSelected] = useState<Set<string>>(new Set());
	const [loading, setLoading] = useState(false);
	const [running, setRunning] = useState(false);
	const [error, setError] = useState<string | null>(null);
	const [progress, setProgress] = useState<Record<string, DraftProgress>>({});
	const [outcomes, setOutcomes] = useState<DraftOutcome[] | null>(null);
	const [apiKey, setApiKey] = useState(settings.ollama_api_key ?? "");

	// Settings load asynchronously, so seed the field once they arrive.
	useEffect(() => {
		setApiKey(settings.ollama_api_key ?? "");
	}, [settings.ollama_api_key]);

	const templatesDir = settings.templates_dir;

	const loadPlan = useCallback(
		async (directory: string) => {
			if (!templatesDir) return;
			setLoading(true);
			setError(null);
			setOutcomes(null);
			setProgress({});
			setPlan(null);
			setPlanFolder(null);
			setSelected(new Set());
			try {
				const result = await invoke<DraftPlan>("plan_client_documents", {
					workingDir: directory,
					templatesDir,
					stage,
				});
				if (directory !== folder) return;
				setPlan(result);
				setPlanFolder(directory);
				setSelected(
					new Set(
						result.documents
							.filter(
								(document) => document.draft_ready && !document.review_filed,
							)
							.map((document) => document.template_rel_path),
					),
				);
			} catch (failure) {
				setPlan(null);
				setError(String(failure));
			} finally {
				setLoading(false);
			}
		},
		[folder, reloadKey, stage, templatesDir],
	);

	const refreshPlan = useCallback(
		async (directory: string) => {
			if (!templatesDir) return;
			try {
				const result = await invoke<DraftPlan>("plan_client_documents", {
					workingDir: directory,
					templatesDir,
					stage,
				});
				if (directory !== folder) return;
				setPlan(result);
				setPlanFolder(directory);
				setSelected((current) => {
					const available = new Set(
						result.documents
							.filter(
								(document) => document.draft_ready && !document.review_filed,
							)
							.map((document) => document.template_rel_path),
					);
					return new Set([...current].filter((key) => available.has(key)));
				});
			} catch (failure) {
				setError(String(failure));
			}
		},
		[folder, reloadKey, stage, templatesDir],
	);

	useEffect(() => {
		if (folder) void loadPlan(folder);
	}, [folder, loadPlan]);

	useEffect(() => {
		const pending = listen<DraftProgress>("draft-progress", (event) => {
			setProgress((current) => ({
				...current,
				[event.payload.filename]: event.payload,
			}));
		});
		return () => {
			void pending.then((unlisten) => unlisten());
		};
	}, []);

	const chooseTemplates = async () => {
		const picked = await open({ directory: true, multiple: false });
		if (typeof picked !== "string") return;
		await save({ templates_dir: picked });
	};

	const toggle = (templateRelPath: string) => {
		setSelected((current) => {
			const next = new Set(current);
			if (next.has(templateRelPath)) next.delete(templateRelPath);
			else next.add(templateRelPath);
			return next;
		});
	};

	const runDocuments = useCallback(
		async (documents: PlannedDocument[]) => {
			if (
				!folder ||
				!templatesDir ||
				running ||
				!plan?.ready ||
				planFolder !== folder ||
				documents.length === 0
			)
				return;
			setRunning(true);
			setError(null);
			setOutcomes(null);
			setProgress({});
			if (apiKey !== (settings.ollama_api_key ?? "")) {
				await save({ ollama_api_key: apiKey });
			}
			const requests = documents.map((document) => ({
				template_rel_path: document.template_rel_path,
				filename: document.filename,
			}));
			try {
				const results = await invoke<DraftOutcome[]>("draft_client_documents", {
					workingDir: folder,
					templatesDir,
					documents: requests,
					stage,
					settings: {
						api_key: apiKey,
						agent_repo_dir: settings.agent_repo_dir,
						agent_model: settings.agent_model,
					},
				});
				setOutcomes(results);
				await refreshPlan(folder);
				onChanged?.();
			} catch (failure) {
				setError(String(failure));
			} finally {
				setRunning(false);
			}
		},
		[
			apiKey,
			folder,
			plan?.ready,
			planFolder,
			refreshPlan,
			running,
			onChanged,
			save,
			settings.agent_model,
			settings.agent_repo_dir,
			settings.ollama_api_key,
			stage,
			templatesDir,
		],
	);

	// A ready folder waits for the attorney: the plan lists every document, and
	// only the Draft button starts a run.
	const run = () => {
		if (!plan) return;
		const documents = plan.documents.filter(
			(document) =>
				selected.has(document.template_rel_path) && !document.review_filed,
		);
		void runDocuments(documents);
	};

	const revealStage = async () => {
		if (!folder) return;
		await invoke("open_file_in_os", {
			filePath: `${folder}/${stageFolder}`,
		});
	};

	const openReviewNotes = async () => {
		if (!plan?.review_notes) return;
		await invoke("open_file_in_os", { filePath: plan.review_notes });
	};

	const documents = plan?.documents ?? [];
	const gated = plan !== null && !plan.ready;
	const preparation = stage === "preparation";

	return (
		<div className="flex flex-col gap-6">
			<section className="flex flex-col gap-3 rounded-lg border border-base-300 p-4">
				<SectionHeading>Drafting Setup</SectionHeading>
				<div className="flex items-center gap-3">
					<button className="btn btn-ghost btn-xs" onClick={chooseTemplates}>
						{templatesDir
							? "Change Template Library"
							: "Choose Template Library"}
					</button>
					{templatesDir && (
						<span className="truncate text-xs text-base-content/50">
							{extractFolderName(templatesDir)}
						</span>
					)}
				</div>
				<label className="flex flex-col gap-1">
					<span className="text-xs font-semibold uppercase tracking-wider text-base-content/50">
						Ollama Cloud Key
					</span>
					<input
						type="password"
						className="input input-bordered input-sm max-w-md"
						value={apiKey}
						onChange={(event) => setApiKey(event.target.value)}
						placeholder="Saved to settings, passed to the drafting CLI"
					/>
				</label>
			</section>

			{error && (
				<div className="rounded-lg border border-error/40 bg-error/10 p-3 text-sm whitespace-pre-wrap">
					{error}
				</div>
			)}

			{folder && loading && (
				<p className="text-sm text-base-content/60">
					Reading the questionnaire...
				</p>
			)}

			{gated && plan && (
				<section className="flex flex-col gap-2 rounded-lg border border-warning/40 bg-warning/10 p-4">
					<SectionHeading>Drafting Is Held</SectionHeading>
					<p className="text-sm whitespace-pre-wrap">{plan.gate}</p>
				</section>
			)}

			{plan?.signing_date && (
				<p className="text-sm text-base-content/70">
					Signing Date:{" "}
					<span className="font-medium text-base-content">
						{plan.signing_date}
					</span>
				</p>
			)}

			{documents.length > 0 && (
				<section className="flex flex-col gap-3">
					<div className="flex items-baseline justify-between">
						<SectionHeading>
							{preparation ? "Engagement Letter Draft" : "Documents"}
						</SectionHeading>
						<span className="text-xs text-base-content/50">
							{selected.size} of {documents.length} selected
						</span>
					</div>
					<ul className="flex flex-col divide-y divide-base-200 rounded-lg border border-base-300">
						{documents.map((document) => {
							const state = progress[document.filename];
							return (
								<li
									key={document.template_rel_path}
									className="flex items-start gap-3 p-3"
								>
									<input
										type="checkbox"
										className="checkbox checkbox-sm mt-0.5"
										checked={selected.has(document.template_rel_path)}
										onChange={() => toggle(document.template_rel_path)}
										disabled={running || gated || document.review_filed}
									/>
									<div className="min-w-0 flex-1">
										<div className="flex items-center gap-2">
											<span className="text-sm font-medium">
												{document.label}
											</span>
											{!document.draft_ready && (
												<span className="badge badge-ghost badge-xs">
													Needs Role Assignments
												</span>
											)}
											{document.review_filed && (
												<span className="badge badge-ghost badge-xs">
													Already Filed
												</span>
											)}
										</div>
										<span className="block truncate text-xs text-base-content/50">
											{document.filed_name ?? document.filename}
										</span>
										{state && (
											<span
												className={`mt-1 block text-xs ${state.state === "failed" ? "text-error" : state.state === "done" ? "text-success" : "text-base-content/60"}`}
											>
												{state.state === "running"
													? "Drafting..."
													: state.message}
											</span>
										)}
									</div>
									{state?.state === "running" && (
										<span className="loading loading-spinner loading-xs mt-1" />
									)}
								</li>
							);
						})}
					</ul>
				</section>
			)}

			<div className="flex flex-wrap items-center gap-3">
				<button
					className="btn btn-primary"
					onClick={run}
					disabled={
						running || gated || !folder || selected.size === 0 || !templatesDir
					}
				>
					{running
						? "Drafting..."
						: preparation
							? "Draft Engagement Letter"
							: `Draft ${selected.size} Document${selected.size === 1 ? "" : "s"}`}
				</button>
				{folder && (
					<button className="btn btn-ghost btn-sm" onClick={revealStage}>
						{preparation ? "Open Preparation Folder" : "Open Drafts Folder"}
					</button>
				)}
				{plan?.review_notes && (
					<button className="btn btn-ghost btn-sm" onClick={openReviewNotes}>
						{preparation ? "Open Preparation Notes" : "Open Review Notes"}
					</button>
				)}
			</div>

			{outcomes && (
				<section className="flex flex-col gap-2">
					<SectionHeading>Results</SectionHeading>
					<ul className="flex flex-col gap-1 text-sm">
						{outcomes.map((outcome) => (
							<li key={outcome.filename} className="flex items-start gap-2">
								<span
									className={
										outcome.skipped
											? "text-base-content/50"
											: outcome.ok
												? "text-success"
												: "text-error"
									}
								>
									{outcome.skipped ? "•" : outcome.ok ? "✓" : "✕"}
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
