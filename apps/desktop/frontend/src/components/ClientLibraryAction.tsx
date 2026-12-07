// SPDX-License-Identifier: AGPL-3.0-or-later
import { invoke } from "@tauri-apps/api/core";
import { open } from "@tauri-apps/plugin-dialog";
import { useEffect, useMemo, useState } from "react";
import PageHeader from "@/components/ui/PageHeader";
import { useActionStore } from "@/stores/actionStore";
import { useLibraryStore } from "@/stores/libraryStore";
import { useSettingsStore } from "@/stores/settingsStore";
import { useWorkflowStore } from "@/stores/workflowStore";
import {
	type Badge,
	badgeClassName,
	type ClientStatusEntry,
	type ClientStatusReport,
	clientName,
	countEntries,
	documentErrorText,
	documentSummary,
	engagementBadge,
	lifecycleStageForStep,
	nextStepBadge,
	organizationBadge,
	questionnaireBadge,
	reportClients,
	reportSkipped,
	sortClients,
	syncBadge,
} from "@/utils/clientStatus";

/**
 * Read-only overview of every matter in a client library. The backend computes
 * each row's state; the only action here is opening a client's folder in the
 * Organize screen.
 */
export default function ClientLibraryAction() {
	const { settings, save } = useSettingsStore();
	const root = useLibraryStore((state) => state.root);
	const setRoot = useLibraryStore((state) => state.setRoot);
	const setFolder = useActionStore((state) => state.setFolder);
	const openClient = useWorkflowStore((state) => state.openClient);
	const goToSettings = useWorkflowStore((state) => state.goToSettings);

	const libraryDirs = settings.client_library_dirs ?? [];

	const [report, setReport] = useState<ClientStatusReport | null>(null);
	const [reportRoot, setReportRoot] = useState<string | null>(null);
	const [loading, setLoading] = useState(false);
	const [error, setError] = useState<string | null>(null);
	const [refreshToken, setRefreshToken] = useState(0);

	// Fall back to the first configured library when nothing is selected, and
	// drop a selection whose root was removed from settings elsewhere.
	useEffect(() => {
		if (libraryDirs.length === 0) {
			if (root) setRoot(null);
			return;
		}
		if (!root || !libraryDirs.includes(root)) setRoot(libraryDirs[0]);
	}, [libraryDirs, root, setRoot]);

	// Read on open, when the root changes, and when Refresh asks again.
	useEffect(() => {
		if (!root) {
			setReport(null);
			setReportRoot(null);
			setError(null);
			setLoading(false);
			return;
		}
		let live = true;
		setLoading(true);
		setError(null);
		invoke<ClientStatusReport>("client_library_status", {
			libraryRoot: root,
			agentRepoDir: settings.agent_repo_dir,
		})
			.then((result) => {
				if (!live) return;
				setReport(result);
				setReportRoot(root);
			})
			.catch((failure) => {
				if (!live) return;
				setError(String(failure));
			})
			.finally(() => {
				if (live) setLoading(false);
			});
		return () => {
			live = false;
		};
	}, [root, settings.agent_repo_dir, refreshToken]);

	const clients = useMemo(
		() =>
			sortClients(report && reportRoot === root ? reportClients(report) : []),
		[report, reportRoot, root],
	);

	const scanned = countEntries(report?.scanned_directories);
	const skipped = reportSkipped(report);
	const hasReport = report !== null && reportRoot === root;

	const addLibraryRoot = async () => {
		const selected = await open({
			directory: true,
			multiple: false,
			title: "Add Client Library Folder",
			defaultPath: root ?? undefined,
		});
		if (typeof selected !== "string") return;
		const next = libraryDirs.includes(selected)
			? libraryDirs
			: [...libraryDirs, selected];
		await save({ client_library_dirs: next });
		setRoot(selected);
		setRefreshToken((token) => token + 1);
	};

	const openMatter = (path: string, nextStep: string | null | undefined) => {
		setFolder(path);
		openClient(lifecycleStageForStep(nextStep));
	};

	return (
		<div className="flex h-full flex-col">
			<PageHeader title="Client Library">
				<button
					type="button"
					className="btn btn-ghost btn-sm gap-1.5"
					onClick={() => setRefreshToken((token) => token + 1)}
					disabled={!root || loading}
					title="Read every client folder again"
				>
					{loading && <span className="loading loading-spinner loading-xs" />}
					Refresh
				</button>
				<button
					type="button"
					className="btn btn-outline btn-sm"
					onClick={() => void addLibraryRoot()}
				>
					Add Folder…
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
				<div className="mx-auto flex w-full max-w-[90rem] flex-col gap-5 p-8">
					<p className="max-w-3xl text-sm text-base-content/70">
						Lily reads every client folder in the library and reports what each
						matter needs next. The report is read-only, and Open Client selects
						a folder and opens the step the scan names.
					</p>

					{libraryDirs.length === 0 ? (
						<div className="rounded-xl border border-base-300 bg-base-100 p-10 text-center">
							<p className="mx-auto max-w-md text-sm text-base-content/60">
								No client library is configured yet. A library root is the
								folder that holds the client folders, one per matter, and Lily
								reads every folder under it to report where each matter stands.
							</p>
							<button
								type="button"
								className="btn btn-primary btn-sm mt-5"
								onClick={() => void addLibraryRoot()}
							>
								Choose Library Folder…
							</button>
						</div>
					) : (
						<>
							<div className="flex flex-wrap items-center gap-3">
								<label className="flex min-w-0 items-center gap-2 text-sm">
									<span className="shrink-0 text-base-content/60">
										Library Root
									</span>
									<select
										className="select select-bordered select-sm max-w-xl"
										value={root ?? ""}
										onChange={(event) => setRoot(event.target.value || null)}
									>
										{libraryDirs.map((dir) => (
											<option key={dir} value={dir}>
												{dir}
											</option>
										))}
									</select>
								</label>
							</div>

							{error && (
								<div className="whitespace-pre-wrap rounded-lg border border-error/40 bg-error/10 p-3 text-sm">
									{error}
								</div>
							)}

							{loading && clients.length === 0 && (
								<p className="flex items-center gap-2 text-sm text-base-content/60">
									<span className="loading loading-spinner loading-xs" />
									Reading the library…
								</p>
							)}

							{hasReport && !loading && !error && clients.length === 0 && (
								<div className="rounded-xl border border-base-300 bg-base-100 p-8 text-center">
									<p className="text-sm text-base-content/60">
										This root has no client folders in it.
									</p>
									{(scanned !== undefined || skipped !== undefined) && (
										<p className="mt-1 text-xs text-base-content/40">
											{scanned !== undefined && `${scanned} scanned`}
											{scanned !== undefined &&
												skipped !== undefined &&
												" \u00B7 "}
											{skipped !== undefined && `${skipped} skipped`}
										</p>
									)}
								</div>
							)}

							{hasReport && clients.length > 0 && (
								<p className="text-xs text-base-content/50">
									{clients.length} client{" "}
									{clients.length === 1 ? "folder" : "folders"}
									{scanned !== undefined && ` \u00B7 ${scanned} scanned`}
									{skipped !== undefined && ` \u00B7 ${skipped} skipped`}
								</p>
							)}

							{clients.length > 0 && (
								<div className="overflow-x-auto rounded-xl border border-base-300 bg-base-100 shadow-[0_4px_16px_rgba(0,0,0,0.25)]">
									<table className="table table-sm">
										<thead>
											<tr>
												<th scope="col">Client</th>
												<th scope="col">Organization</th>
												<th scope="col">Sync</th>
												<th scope="col">Questionnaire</th>
												<th scope="col">Engagement</th>
												<th scope="col">Documents</th>
												<th scope="col">Finals</th>
												<th scope="col">Signed</th>
												<th scope="col">Next Step</th>
												<th scope="col">
													<span className="sr-only">Actions</span>
												</th>
											</tr>
										</thead>
										<tbody>
											{clients.map((client) => (
												<ClientRow
													key={client.path}
													client={client}
													onOpen={() =>
														openMatter(client.path, client.next_step)
													}
												/>
											))}
										</tbody>
									</table>
								</div>
							)}
						</>
					)}
				</div>
			</div>
		</div>
	);
}

function ClientRow({
	client,
	onOpen,
}: {
	client: ClientStatusEntry;
	onOpen: () => void;
}) {
	const reviewCount = client.questionnaire?.review_count ?? 0;
	const readyCount = client.documents?.ready ?? 0;
	const blockedCount = client.documents?.blocked ?? 0;
	const engagementReasons = client.engagement?.reasons?.join("; ");
	const documentError = documentErrorText(client.documents);

	return (
		<tr
			className={
				client.next_step === "wait_for_sync" ? "bg-warning/5" : undefined
			}
		>
			<td className="max-w-56">
				<div className="truncate font-medium">{clientName(client)}</div>
				<div
					className="truncate font-mono text-xs text-base-content/40"
					title={client.path}
				>
					{client.path}
				</div>
			</td>
			<td>
				<StateBadge badge={organizationBadge(client.organization)} />
			</td>
			<td>
				<StateBadge
					badge={syncBadge(client.sync?.state)}
					title={client.sync?.message}
				/>
			</td>
			<td>
				<StateBadge
					badge={questionnaireBadge(client.questionnaire?.state)}
					title={client.questionnaire?.problem}
				/>
				{reviewCount > 0 && (
					<div className="mt-1 text-xs text-base-content/50">
						{reviewCount} to review
					</div>
				)}
			</td>
			<td>
				<StateBadge
					badge={engagementBadge(client.engagement?.state)}
					title={engagementReasons}
				/>
				{client.engagement?.signing_date && (
					<div className="mt-1 text-xs text-base-content/50">
						Signing date {client.engagement.signing_date}
					</div>
				)}
			</td>
			<td>
				<div>{documentSummary(client.documents)}</div>
				<div className="mt-1 flex flex-wrap gap-1">
					{readyCount > 0 && (
						<span className="badge badge-ghost badge-xs whitespace-nowrap">
							{readyCount} ready to draft
						</span>
					)}
					{blockedCount > 0 && (
						<span className="badge badge-warning badge-xs whitespace-nowrap">
							{blockedCount} blocked
						</span>
					)}
				</div>
				{documentError && (
					<div className="mt-1 max-w-48 whitespace-pre-wrap text-xs text-error">
						{documentError}
					</div>
				)}
			</td>
			<td className="tabular-nums">{client.finals_count ?? "\u2014"}</td>
			<td className="tabular-nums">{client.signed_count ?? "\u2014"}</td>
			<td className="max-w-72">
				<StateBadge badge={nextStepBadge(client.next_step)} />
				{client.message && (
					<div className="mt-1 text-xs text-base-content/60">
						{client.message}
					</div>
				)}
			</td>
			<td className="text-right">
				<button
					type="button"
					className="btn btn-primary btn-sm whitespace-nowrap"
					onClick={onOpen}
				>
					Open Client
				</button>
			</td>
		</tr>
	);
}

function StateBadge({ badge, title }: { badge: Badge; title?: string | null }) {
	return (
		<span
			className={`badge badge-sm whitespace-nowrap ${badgeClassName(badge.tone)}`}
			title={title ?? undefined}
		>
			{badge.label}
		</span>
	);
}
