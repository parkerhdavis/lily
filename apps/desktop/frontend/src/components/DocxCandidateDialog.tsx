// SPDX-License-Identifier: AGPL-3.0-or-later
import { invoke } from "@tauri-apps/api/core";
import { useEffect, useRef, useState } from "react";
import DiffView from "@/components/DiffView";
import type { DocxAgentCandidateReport } from "@/types";

export default function DocxCandidateDialog({
	candidate,
	busy,
	onDiscard,
	onApprove,
}: {
	candidate: DocxAgentCandidateReport | null;
	busy: boolean;
	onDiscard: () => Promise<void>;
	onApprove: () => Promise<void>;
}) {
	const dialogRef = useRef<HTMLDialogElement>(null);
	const [tab, setTab] = useState<"candidate" | "diff">("candidate");

	useEffect(() => {
		const dialog = dialogRef.current;
		if (!dialog) return;
		if (candidate && !dialog.open) {
			setTab("candidate");
			dialog.showModal();
		} else if (!candidate && dialog.open) {
			dialog.close();
		}
	}, [candidate]);

	return (
		<dialog
			ref={dialogRef}
			className="modal"
			onClose={() => {
				if (candidate && !busy) void onDiscard();
			}}
		>
			<div className="modal-box max-w-5xl">
				<h3 className="text-lg font-semibold">Review the agent's draft</h3>
				{candidate && (
					<p className="mt-1 text-xs text-base-content/60">
						{candidate.proposed_filename} · {candidate.reviewed_pages.length}{" "}
						page{candidate.reviewed_pages.length === 1 ? "" : "s"} reviewed
					</p>
				)}
				{candidate && !candidate.approvable && (
					<div className="alert alert-error mt-3 py-2 text-xs">
						Resolve the errors or gaps before approving this candidate.
					</div>
				)}
				{candidate?.flags.map((flag, index) => (
					<div
						key={`${flag.severity}-${index}`}
						className={`alert mt-3 py-2 text-xs ${
							flag.severity === "gap" || flag.severity === "error"
								? "alert-error"
								: flag.severity === "warning"
									? "alert-warning"
									: "alert-info"
						}`}
					>
						<span className="font-semibold uppercase">{flag.severity}</span>
						<span>{flag.message}</span>
					</div>
				))}
				{candidate?.summary && (
					<details className="mt-3 rounded border border-base-300 bg-base-200/40 p-2 text-xs">
						<summary className="cursor-pointer font-semibold">
							Agent's drafting and page-review notes
						</summary>
						<pre className="mt-2 whitespace-pre-wrap font-sans">
							{candidate.summary}
						</pre>
					</details>
				)}
				<div role="tablist" className="tabs tabs-boxed mt-3 w-fit">
					<button
						type="button"
						role="tab"
						className={`tab ${tab === "candidate" ? "tab-active" : ""}`}
						onClick={() => setTab("candidate")}
					>
						Candidate
					</button>
					<button
						type="button"
						role="tab"
						className={`tab ${tab === "diff" ? "tab-active" : ""}`}
						onClick={() => setTab("diff")}
					>
						Changes from the base
					</button>
				</div>
				{tab === "candidate" ? (
					<div
						className="mt-3 max-h-[60vh] overflow-auto rounded border border-base-300 bg-base-100 p-6 prose prose-sm max-w-none"
						dangerouslySetInnerHTML={{
							__html: candidate?.candidate_html ?? "",
						}}
					/>
				) : (
					<div className="mt-3">
						<DiffView
							diff={candidate?.diff ?? []}
							emptyMessage="The candidate matches the base document."
						/>
					</div>
				)}
				<div className="modal-action">
					<button
						type="button"
						className="btn btn-sm"
						onClick={() => void onDiscard()}
						disabled={busy}
					>
						Discard
					</button>
					<button
						type="button"
						className="btn btn-sm"
						onClick={() =>
							candidate &&
							void invoke("open_file_in_os", {
								filePath: candidate.candidate_path,
							})
						}
						disabled={!candidate}
					>
						Open candidate
					</button>
					<button
						type="button"
						className="btn btn-primary btn-sm"
						onClick={() => void onApprove()}
						disabled={busy || !candidate?.approvable}
					>
						{busy ? (
							<span className="loading loading-spinner loading-xs" />
						) : (
							"Approve as draft"
						)}
					</button>
				</div>
			</div>
			<form method="dialog" className="modal-backdrop">
				<button type="submit" disabled={busy}>
					close
				</button>
			</form>
		</dialog>
	);
}
