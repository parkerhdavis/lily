// SPDX-License-Identifier: AGPL-3.0-or-later
import { invoke } from "@tauri-apps/api/core";
import { useState } from "react";

/** The executed PDFs, with the folder revealed rather than edited. */
export default function SignedAction({
	clientDir,
	folder,
	signedCount,
	finalsCount,
}: {
	clientDir: string;
	folder: string;
	signedCount: number;
	finalsCount: number;
}) {
	const [error, setError] = useState<string | null>(null);

	const reveal = async () => {
		setError(null);
		try {
			await invoke("open_file_in_os", { filePath: `${clientDir}/${folder}` });
		} catch (failure) {
			setError(String(failure));
		}
	};

	const summary =
		signedCount > 0
			? `${signedCount} signed PDF${signedCount === 1 ? " is" : "s are"} filed here.`
			: finalsCount > 0
				? `${finalsCount} final PDF${finalsCount === 1 ? " is" : "s are"} ready. File each signed PDF here once the clients sign.`
				: "File each signed PDF here once the clients sign.";

	return (
		<div className="flex flex-col gap-4">
			<p className="text-sm text-base-content/70">{summary}</p>
			{error && (
				<div className="rounded-lg border border-error/40 bg-error/10 p-3 text-sm whitespace-pre-wrap">
					{error}
				</div>
			)}
			<div>
				<button
					type="button"
					className="btn btn-outline"
					onClick={() => void reveal()}
				>
					Open Signed Folder
				</button>
			</div>
		</div>
	);
}
