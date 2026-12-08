// SPDX-License-Identifier: AGPL-3.0-or-later
import { invoke } from "@tauri-apps/api/core";
import { useCallback, useEffect, useState } from "react";
import SectionHeading from "@/components/ui/SectionHeading";
import { useActionStore } from "@/stores/actionStore";
import type { ClientNamingReport } from "@/utils/clientStatus";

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

export default function TidyAction({
	onChanged,
	naming,
}: {
	onChanged?: () => void;
	naming?: ClientNamingReport | null;
}) {
	const folder = useActionStore((state) => state.folder);
	const [plan, setPlan] = useState<TidyOperation[]>([]);
	const [selected, setSelected] = useState<Set<number>>(new Set());
	const [loading, setLoading] = useState(false);
	const [applying, setApplying] = useState(false);
	const [error, setError] = useState<string | null>(null);
	const [results, setResults] = useState<TidyResult[] | null>(null);
	const [planned, setPlanned] = useState(false);

	const loadPlan = useCallback(
		async (directory: string, keepResults = false) => {
			setLoading(true);
			setError(null);
			if (!keepResults) setResults(null);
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
		},
		[],
	);

	useEffect(() => {
		if (folder) void loadPlan(folder);
	}, [folder, loadPlan]);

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
			await loadPlan(folder, true);
			onChanged?.();
		} catch (failure) {
			setError(String(failure));
		} finally {
			setApplying(false);
		}
	};

	const structural = naming?.structural ?? [];
	const advisory = naming?.advisory ?? [];

	return (
		<div className="flex flex-col gap-6">
			<div className="flex flex-col gap-6">
				{error && (
					<div className="rounded-lg border border-error/40 bg-error/10 p-3 text-sm whitespace-pre-wrap">
						{error}
					</div>
				)}

				{folder && loading && (
					<p className="text-sm text-base-content/60">Reading the folder...</p>
				)}

				{(structural.length > 0 || advisory.length > 0) && (
					<section className="flex flex-col gap-3">
						<SectionHeading>File Names and Stages</SectionHeading>
						<ul className="flex flex-col divide-y divide-base-200 rounded-lg border border-base-300">
							{[...structural, ...advisory].map((issue) => {
								const needsOrganize = structural.includes(issue);
								return (
									<li
										key={`${issue.kind}-${issue.path}`}
										className="flex items-start gap-3 p-3"
									>
										<span
											className={`badge badge-xs mt-0.5 ${
												needsOrganize ? "badge-warning" : "badge-ghost"
											}`}
										>
											{needsOrganize ? "Organize" : "Note"}
										</span>
										<div className="min-w-0 flex-1">
											<span className="block text-sm">{short(issue.path)}</span>
											<span className="block text-xs text-base-content/50">
												{issue.message}
											</span>
										</div>
									</li>
								);
							})}
						</ul>
					</section>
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
