// SPDX-License-Identifier: AGPL-3.0-or-later
import { invoke } from "@tauri-apps/api/core";
import { useState } from "react";

/** The executed instruments, with the folder revealed rather than edited. */
export default function SigningsAction({
	clientDir,
	folder,
	signedCount,
}: {
	clientDir: string;
	folder: string;
	signedCount: number;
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

	return (
		<div className="flex flex-col gap-4">
			<p className="text-sm text-base-content/70">
				{signedCount === 0
					? "File each executed instrument here once the clients sign."
					: `${signedCount} signed document${signedCount === 1 ? " is" : "s are"} filed here.`}
			</p>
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
					Open Signings Folder
				</button>
			</div>
		</div>
	);
}
