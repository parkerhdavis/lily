// SPDX-License-Identifier: AGPL-3.0-or-later
import { invoke } from "@tauri-apps/api/core";
import { open } from "@tauri-apps/plugin-dialog";
import { useCallback, useEffect, useState } from "react";
import ActionNav from "@/components/ActionNav";
import SectionHeading from "@/components/ui/SectionHeading";
import { useSettingsStore } from "@/stores/settingsStore";
import { extractFolderName } from "@/utils/path";

interface TidyOperation {
	kind: string;
	from: string;
	to: string;
	reason: string;
}

interface TidyResult {
	kind: string;
	path: string;
	ok: boolean;
	message: string;
}

function short(path: string): string {
	const parts = path.replace(/\\/g, "/").split("/").filter(Boolean);
	return parts.slice(-2).join("/");
}

export default function TidyAction() {
	const { save } = useSettingsStore();
	const [folder, setFolder] = useState<string | null>(null);
	const [plan, setPlan] = useState<TidyOperation[]>([]);
	const [selected, setSelected] = useState<Set<number>>(new Set());
	const [loading, setLoading] = useState(false);
	const [applying, setApplying] = useState(false);
	const [error, setError] = useState<string | null>(null);
	const [results, setResults] = useState<TidyResult[] | null>(null);
	const [planned, setPlanned] = useState(false);

	const loadPlan = useCallback(async (directory: string) => {
		setLoading(true);
		setError(null);
		setResults(null);
		try {
			const operations = await invoke<TidyOperation[]>("plan_folder_tidy", {
				workingDir: directory,
			});
			setPlan(operations);
			setSelected(new Set(operations.map((_, index) => index)));
			setPlanned(true);
		} catch (failure) {
			setPlan([]);
			setPlanned(false);
			setError(String(failure));
		} finally {
			setLoading(false);
		}
	}, []);

	useEffect(() => {
		if (folder) void loadPlan(folder);
	}, [folder, loadPlan]);

	const chooseFolder = async () => {
		const picked = await open({ directory: true, multiple: false });
		if (typeof picked !== "string") return;
		setFolder(picked);
		await save({ last_working_dir: picked });
	};

	const toggle = (index: number) => {
		setSelected((current) => {
			const next = new Set(current);
			if (next.has(index)) next.delete(index);
			else next.add(index);
			return next;
		});
	};

	const apply = async () => {
		if (!folder) return;
		setApplying(true);
		setError(null);
		try {
			const chosen = plan.filter((_, index) => selected.has(index));
			const applied = await invoke<TidyResult[]>("apply_folder_tidy", {
				workingDir: folder,
				operations: chosen,
			});
			setResults(applied);
			setPlan([]);
			setSelected(new Set());
		} catch (failure) {
			setError(String(failure));
		} finally {
			setApplying(false);
		}
	};

	const revealFolder = async () => {
		if (!folder) return;
		await invoke("open_file_in_os", { filePath: folder });
	};

	return (
		<div className="h-full overflow-y-auto">
			<div className="mx-auto flex max-w-4xl flex-col gap-6 p-8">
				<ActionNav />
				<header className="flex flex-col gap-2">
					<h1 className="text-2xl font-semibold">Tidy a client folder</h1>
					<p className="text-sm text-base-content/70">
						Lily proposes the moves and renames that put a folder in the shape
						the other actions expect. Nothing happens until you apply the
						proposal.
					</p>
				</header>

				<section className="flex items-center gap-3">
					<button className="btn btn-outline btn-sm" onClick={chooseFolder}>
						Choose folder
					</button>
					<span className="truncate text-sm text-base-content/70">
						{folder ? extractFolderName(folder) : "No folder selected"}
					</span>
					{folder && (
						<button className="btn btn-ghost btn-xs" onClick={revealFolder}>
							Reveal
						</button>
					)}
				</section>

				{error && (
					<div className="rounded-lg border border-error/40 bg-error/10 p-3 text-sm whitespace-pre-wrap">
						{error}
					</div>
				)}

				{folder && loading && (
					<p className="text-sm text-base-content/60">Reading the folder...</p>
				)}

				{plan.length > 0 && (
					<section className="flex flex-col gap-3">
						<div className="flex items-baseline justify-between">
							<SectionHeading>Proposed changes</SectionHeading>
							<span className="text-xs text-base-content/50">
								{selected.size} of {plan.length} selected
							</span>
						</div>
						<ul className="flex flex-col divide-y divide-base-200 rounded-lg border border-base-300">
							{plan.map((operation, index) => (
								<li
									key={`${operation.kind}-${index}`}
									className="flex items-start gap-3 p-3"
								>
									<input
										type="checkbox"
										className="checkbox checkbox-sm mt-0.5"
										checked={selected.has(index)}
										onChange={() => toggle(index)}
										disabled={applying}
									/>
									<div className="min-w-0 flex-1">
										<span className="block text-sm">
											{operation.kind === "create-folder"
												? `Create ${short(operation.to)}`
												: `${short(operation.from)} → ${short(operation.to)}`}
										</span>
										<span className="block text-xs text-base-content/50">
											{operation.reason}
										</span>
									</div>
								</li>
							))}
						</ul>
					</section>
				)}

				{folder && planned && !loading && plan.length === 0 && !results && (
					<p className="text-sm text-base-content/60">
						The folder is already in shape.
					</p>
				)}

				<div className="flex items-center gap-3">
					<button
						className="btn btn-primary"
						onClick={apply}
						disabled={applying || selected.size === 0}
					>
						{applying
							? "Applying..."
							: `Apply ${selected.size} change${selected.size === 1 ? "" : "s"}`}
					</button>
					{folder && (
						<button
							className="btn btn-ghost btn-sm"
							onClick={() => void loadPlan(folder)}
							disabled={loading || applying}
						>
							Re-plan
						</button>
					)}
				</div>

				{results && (
					<section className="flex flex-col gap-2">
						<SectionHeading>Applied</SectionHeading>
						<ul className="flex flex-col gap-1 text-sm">
							{results.map((result) => (
								<li
									key={`${result.kind}-${result.path}`}
									className="flex items-start gap-2"
								>
									<span className={result.ok ? "text-success" : "text-warning"}>
										{result.ok ? "✓" : "•"}
									</span>
									<span className="min-w-0 flex-1">
										{short(result.path)} — {result.message}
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
