// SPDX-License-Identifier: AGPL-3.0-or-later
import { invoke } from "@tauri-apps/api/core";
import { useEffect, useState } from "react";
import { useSettingsStore } from "@/stores/settingsStore";

interface EngagementDetection {
	ready: boolean;
	message: string;
}

/**
 * Read the engagement folder into `Engagement.json` and its readable view.
 * The record is the gate drafting reads, so this panel reports what the
 * reading found rather than deciding anything itself.
 */
export default function EngagementAction({
	clientDir,
	onChanged,
}: {
	clientDir: string;
	onChanged?: () => void;
}) {
	const { settings, save } = useSettingsStore();
	const [apiKey, setApiKey] = useState(settings.ollama_api_key ?? "");
	const [running, setRunning] = useState(false);
	const [error, setError] = useState<string | null>(null);
	const [message, setMessage] = useState<string | null>(null);

	useEffect(() => {
		setApiKey(settings.ollama_api_key ?? "");
	}, [settings.ollama_api_key]);

	const readEngagement = async () => {
		setRunning(true);
		setError(null);
		setMessage(null);
		if (apiKey !== (settings.ollama_api_key ?? "")) {
			await save({ ollama_api_key: apiKey });
		}
		try {
			const detection = await invoke<EngagementDetection>(
				"detect_client_engagement",
				{
					workingDir: clientDir,
					agentRepoDir: settings.agent_repo_dir,
					agentModel: settings.agent_model,
					apiKey,
				},
			);
			setMessage(detection.message);
			onChanged?.();
		} catch (failure) {
			setError(String(failure));
		} finally {
			setRunning(false);
		}
	};

	return (
		<div className="flex flex-col gap-4">
			<label className="flex flex-col gap-1">
				<span className="text-xs font-semibold uppercase tracking-wider text-base-content/50">
					Ollama Cloud key
				</span>
				<input
					type="password"
					className="input input-bordered input-sm max-w-md"
					value={apiKey}
					onChange={(event) => setApiKey(event.target.value)}
					placeholder="Saved to settings, passed to the engagement reader"
				/>
			</label>

			{error && (
				<div className="rounded-lg border border-error/40 bg-error/10 p-3 text-sm whitespace-pre-wrap">
					{error}
				</div>
			)}

			{message && <p className="text-sm text-base-content/70">{message}</p>}

			<div>
				<button
					type="button"
					className="btn btn-primary"
					onClick={() => void readEngagement()}
					disabled={running}
				>
					{running ? "Reading engagement files..." : "Read Engagement Files"}
				</button>
			</div>
		</div>
	);
}
