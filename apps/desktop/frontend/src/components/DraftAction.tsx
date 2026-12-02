// SPDX-License-Identifier: AGPL-3.0-or-later
import { invoke } from "@tauri-apps/api/core";
import { listen } from "@tauri-apps/api/event";
import { open } from "@tauri-apps/plugin-dialog";
import { useCallback, useEffect, useState } from "react";
import ActionNav from "@/components/ActionNav";
import SectionHeading from "@/components/ui/SectionHeading";
import { useSettingsStore } from "@/stores/settingsStore";
import { extractFolderName } from "@/utils/path";

interface PlannedDocument {
	id: string;
	template_rel_path: string;
	label: string;
	filename: string;
	client_key: string | null;
	draft_ready: boolean;
}

interface DraftProgress {
	index: number;
	total: number;
	filename: string;
	state: "running" | "done" | "failed";
	message: string;
}

interface DraftOutcome {
	filename: string;
	output: string | null;
	ok: boolean;
	message: string;
}

const DRAFTS_DIRECTORY = "1 - Drafts";

export default function DraftAction() {
	const { settings, save } = useSettingsStore();
	const [folder, setFolder] = useState<string | null>(
		settings.last_working_dir ?? null,
	);
	const [plan, setPlan] = useState<PlannedDocument[]>([]);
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
			try {
				const documents = await invoke<PlannedDocument[]>(
					"plan_client_documents",
					{ workingDir: directory, templatesDir },
				);
				setPlan(documents);
				setSelected(
					new Set(
						documents
							.filter((document) => document.draft_ready)
							.map((document) => document.template_rel_path),
					),
				);
			} catch (failure) {
				setPlan([]);
				setError(String(failure));
			} finally {
				setLoading(false);
			}
		},
		[templatesDir],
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

	const chooseFolder = async () => {
		const picked = await open({ directory: true, multiple: false });
		if (typeof picked !== "string") return;
		setFolder(picked);
		setOutcomes(null);
		await save({ last_working_dir: picked });
	};

	const toggle = (templateRelPath: string) => {
		setSelected((current) => {
			const next = new Set(current);
			if (next.has(templateRelPath)) next.delete(templateRelPath);
			else next.add(templateRelPath);
			return next;
		});
	};

	const run = async () => {
		if (!folder || selected.size === 0) return;
		setRunning(true);
		setError(null);
		setOutcomes(null);
		setProgress({});
		if (apiKey !== (settings.ollama_api_key ?? "")) {
			await save({ ollama_api_key: apiKey });
		}
		const documents = plan
			.filter((document) => selected.has(document.template_rel_path))
			.map((document) => ({
				template_rel_path: document.template_rel_path,
				filename: document.filename,
			}));
		try {
			const results = await invoke<DraftOutcome[]>("draft_client_documents", {
				workingDir: folder,
				templatesDir: templatesDir,
				documents,
				apiKey,
				agentRepoDir: settings.agent_repo_dir,
				agentModel: settings.agent_model,
			});
			setOutcomes(results);
		} catch (failure) {
			setError(String(failure));
		} finally {
			setRunning(false);
		}
	};

	const revealDrafts = async () => {
		if (!folder) return;
		await invoke("open_file_in_os", {
			filePath: `${folder}/${DRAFTS_DIRECTORY}`,
		});
	};

	return (
		<div className="h-full overflow-y-auto">
			<div className="mx-auto flex max-w-4xl flex-col gap-6 p-8">
				<ActionNav />
				<header className="flex flex-col gap-2">
					<h1 className="text-2xl font-semibold">Draft documents</h1>
					<p className="text-sm text-base-content/70">
						Pick a client folder with its questionnaire. Lily drafts each
						document from the template and files a review copy in the folder's
						drafts.
					</p>
				</header>

				<section className="flex flex-col gap-3 rounded-lg border border-base-300 p-4">
					<SectionHeading>Client folder</SectionHeading>
					<div className="flex items-center gap-3">
						<button className="btn btn-outline btn-sm" onClick={chooseFolder}>
							Choose folder
						</button>
						<span className="truncate text-sm text-base-content/70">
							{folder ? extractFolderName(folder) : "No folder selected"}
						</span>
					</div>
					<div className="flex items-center gap-3">
						<button className="btn btn-ghost btn-xs" onClick={chooseTemplates}>
							{templatesDir
								? "Change template library"
								: "Choose template library"}
						</button>
						{templatesDir && (
							<span className="truncate text-xs text-base-content/50">
								{extractFolderName(templatesDir)}
							</span>
						)}
					</div>
					<label className="flex flex-col gap-1">
						<span className="text-xs font-semibold uppercase tracking-wider text-base-content/50">
							Ollama Cloud key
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

				{plan.length > 0 && (
					<section className="flex flex-col gap-3">
						<div className="flex items-baseline justify-between">
							<SectionHeading>Documents</SectionHeading>
							<span className="text-xs text-base-content/50">
								{selected.size} of {plan.length} selected
							</span>
						</div>
						<ul className="flex flex-col divide-y divide-base-200 rounded-lg border border-base-300">
							{plan.map((document) => {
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
											disabled={running}
										/>
										<div className="min-w-0 flex-1">
											<div className="flex items-center gap-2">
												<span className="text-sm font-medium">
													{document.label}
												</span>
												{!document.draft_ready && (
													<span className="badge badge-ghost badge-xs">
														needs role assignments
													</span>
												)}
											</div>
											<span className="block truncate text-xs text-base-content/50">
												{document.filename}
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

				<div className="flex items-center gap-3">
					<button
						className="btn btn-primary"
						onClick={run}
						disabled={
							running || !folder || selected.size === 0 || !templatesDir
						}
					>
						{running
							? "Drafting..."
							: `Draft ${selected.size} document${selected.size === 1 ? "" : "s"}`}
					</button>
					{folder && (
						<button className="btn btn-ghost btn-sm" onClick={revealDrafts}>
							Open drafts folder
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
		</div>
	);
}
