// SPDX-License-Identifier: AGPL-3.0-or-later
import { invoke } from "@tauri-apps/api/core";
import { useCallback, useEffect, useState } from "react";
import DraftAction from "@/components/DraftAction";
import EngagementAction from "@/components/EngagementAction";
import FinalizeAction from "@/components/FinalizeAction";
import QuestionnaireAction from "@/components/QuestionnaireAction";
import SignedAction from "@/components/SignedAction";
import TidyAction from "@/components/TidyAction";
import PageHeader from "@/components/ui/PageHeader";
import { useActionStore } from "@/stores/actionStore";
import { useSettingsStore } from "@/stores/settingsStore";
import { useWorkflowStore } from "@/stores/workflowStore";
import type { LifecycleStep, LifecycleStepId } from "@/types";
import type { ClientStatusEntry } from "@/utils/clientStatus";
import { extractFolderName } from "@/utils/path";

/**
 * One client's lifecycle. The six steps are the six folders the client folder
 * holds, and each step opens the one action that advances it.
 */
export default function ClientLifecycle() {
	const folder = useActionStore((state) => state.folder);
	const { settings } = useSettingsStore();
	const stage = useWorkflowStore((state) => state.clientStage);
	const setStage = useWorkflowStore((state) => state.setClientStage);
	const goToLibrary = useWorkflowStore((state) => state.goToLibrary);
	const goToSettings = useWorkflowStore((state) => state.goToSettings);

	const [matter, setMatter] = useState<ClientStatusEntry | null>(null);
	const [loading, setLoading] = useState(false);
	const [error, setError] = useState<string | null>(null);

	const refresh = useCallback(async () => {
		if (!folder) return;
		setLoading(true);
		setError(null);
		try {
			const result = await invoke<ClientStatusEntry>("client_lifecycle", {
				clientDir: folder,
				agentRepoDir: settings.agent_repo_dir,
			});
			setMatter(result);
		} catch (failure) {
			setError(String(failure));
		} finally {
			setLoading(false);
		}
	}, [folder, settings.agent_repo_dir]);

	useEffect(() => {
		if (folder) void refresh();
		else goToLibrary();
	}, [folder, refresh, goToLibrary]);

	if (!folder) return null;

	const steps: LifecycleStep[] = matter?.lifecycle ?? [];
	const active = steps.find((step) => step.id === stage) ?? steps[0] ?? null;
	const source = steps.find((step) => step.id === "source");
	const needsSource = source?.state === "review" && active?.id !== "source";
	const draftKey = [
		matter?.questionnaire?.state,
		matter?.questionnaire?.review_count,
		matter?.engagement?.state,
		matter?.engagement?.signing_date,
		matter?.engagement_letter?.filename,
	].join("|");
	const finalsKey = [matter?.drafts_present, matter?.finals_count].join("|");

	return (
		<div className="flex h-full flex-col">
			<PageHeader
				title={matter?.name ?? extractFolderName(folder)}
				subtitle="Client Lifecycle"
				onBack={goToLibrary}
				backLabel="Clients"
			>
				<button
					type="button"
					className="btn btn-ghost btn-sm gap-1.5"
					onClick={() => void refresh()}
					disabled={loading}
				>
					{loading && <span className="loading loading-spinner loading-xs" />}
					Refresh
				</button>
				<button
					type="button"
					className="btn btn-ghost btn-sm"
					onClick={goToSettings}
					title="Settings"
				>
					<svg
						xmlns="http://www.w3.org/2000/svg"
						viewBox="0 0 20 20"
						fill="currentColor"
						className="size-4"
					>
						<title>Settings</title>
						<path
							fillRule="evenodd"
							d="M7.84 1.804A1 1 0 0 1 8.82 1h2.36a1 1 0 0 1 .98.804l.331 1.652a6.993 6.993 0 0 1 1.929 1.115l1.598-.54a1 1 0 0 1 1.186.447l1.18 2.044a1 1 0 0 1-.205 1.251l-1.267 1.113a7.047 7.047 0 0 1 0 2.228l1.267 1.113a1 1 0 0 1 .206 1.25l-1.18 2.045a1 1 0 0 1-1.187.447l-1.598-.54a6.993 6.993 0 0 1-1.929 1.115l-.33 1.652a1 1 0 0 1-.98.804H8.82a1 1 0 0 1-.98-.804l-.331-1.652a6.993 6.993 0 0 1-1.929-1.115l-1.598.54a1 1 0 0 1-1.186-.447l-1.18-2.044a1 1 0 0 1 .205-1.251l1.267-1.114a7.05 7.05 0 0 1 0-2.227L1.821 7.773a1 1 0 0 1-.206-1.25l1.18-2.045a1 1 0 0 1 1.187-.447l1.598.54A6.992 6.992 0 0 1 7.51 3.456l.33-1.652ZM10 13a3 3 0 1 0 0-6 3 3 0 0 0 0 6Z"
							clipRule="evenodd"
						/>
					</svg>
				</button>
			</PageHeader>

			<div className="flex-1 overflow-y-auto">
				<div className="mx-auto flex w-full max-w-[84rem] flex-col gap-5 p-8">
					{matter?.sync?.state === "not_ready" && (
						<div className="whitespace-pre-wrap rounded-lg border border-warning/40 bg-warning/10 p-3 text-sm">
							{matter.sync.message}
						</div>
					)}

					{error && (
						<div className="whitespace-pre-wrap rounded-lg border border-error/40 bg-error/10 p-3 text-sm">
							{error}
						</div>
					)}

					{steps.length > 0 ? (
						<div className="grid grid-cols-6 gap-2">
							{steps.map((step) => (
								<LifecycleTab
									key={step.id}
									step={step}
									active={step.id === active?.id}
									onClick={() => setStage(step.id as LifecycleStepId)}
								/>
							))}
						</div>
					) : (
						!loading && (
							<p className="text-sm text-base-content/60">
								Reading the client folder…
							</p>
						)
					)}

					{active && (
						<section className="flex flex-col gap-5 rounded-xl border border-base-300 bg-base-100 p-6">
							<header className="flex flex-col gap-1">
								<div className="flex items-center gap-3">
									<h1 className="text-xl font-semibold">{active.label}</h1>
									<StateBadge state={active.state} />
								</div>
								<p className="max-w-3xl text-sm text-base-content/60">
									{active.purpose}
								</p>
								<p className="max-w-3xl text-sm text-base-content/70">
									{active.detail}
								</p>
							</header>

							{needsSource ? (
								<div className="rounded-lg border border-warning/40 bg-warning/10 p-3 text-sm">
									Organize the folder first. The Source step settles every
									lifecycle folder before the later steps work on them.
								</div>
							) : (
								<>
									{active.id === "source" && (
										<TidyAction onChanged={refresh} naming={matter?.naming} />
									)}
									{active.id === "preparation" && (
										<>
											<QuestionnaireAction
												questionnaireFolder={active.folder}
												onChanged={refresh}
											/>
											<DraftAction
												stageFolder={active.folder}
												stage="preparation"
												reloadKey={draftKey}
												onChanged={refresh}
											/>
											<FinalizeAction
												stage="preparation"
												stageFolder={active.folder}
												reloadKey={draftKey}
												onChanged={refresh}
											/>
										</>
									)}
									{active.id === "engagement" && (
										<EngagementAction clientDir={folder} onChanged={refresh} />
									)}
									{active.id === "drafts" && (
										<DraftAction
											stageFolder={active.folder}
											stage="drafts"
											reloadKey={draftKey}
											onChanged={refresh}
										/>
									)}
									{active.id === "finals" && (
										<FinalizeAction
											stage="drafts"
											stageFolder={active.folder}
											reloadKey={finalsKey}
											onChanged={refresh}
										/>
									)}
									{active.id === "signed" && (
										<SignedAction
											clientDir={folder}
											folder={active.folder}
											signedCount={matter?.signed_count ?? 0}
											finalsCount={matter?.finals_count ?? 0}
										/>
									)}
								</>
							)}
						</section>
					)}
				</div>
			</div>
		</div>
	);
}

function LifecycleTab({
	step,
	active,
	onClick,
}: {
	step: LifecycleStep;
	active: boolean;
	onClick: () => void;
}) {
	return (
		<button
			type="button"
			onClick={onClick}
			className={`flex flex-col items-start gap-1 rounded-lg border p-3 text-left transition-colors ${
				active
					? "border-primary bg-primary/10"
					: "border-base-300 bg-base-100 hover:bg-base-200/60"
			}`}
		>
			<span className="text-sm font-semibold">{step.label}</span>
			<span className="font-mono text-xs text-base-content/40">
				{step.folder}
			</span>
			<StateBadge state={step.state} />
		</button>
	);
}

function StateBadge({ state }: { state: string }) {
	const tone =
		state === "ready" || state === "complete"
			? "badge-success"
			: state === "review"
				? "badge-warning"
				: state === "missing"
					? "badge-error"
					: "badge-ghost";
	const label = state.charAt(0).toUpperCase() + state.slice(1);
	return (
		<span className={`badge badge-sm whitespace-nowrap ${tone}`}>{label}</span>
	);
}
