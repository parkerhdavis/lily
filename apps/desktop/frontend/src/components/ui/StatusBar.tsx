// SPDX-License-Identifier: AGPL-3.0-or-later
import { invoke } from "@tauri-apps/api/core";
import { useActionStore } from "@/stores/actionStore";
import { useSettingsStore } from "@/stores/settingsStore";
import { useToastStore } from "@/stores/toastStore";
import { useWorkflowStore } from "@/stores/workflowStore";
import { extractFolderName } from "@/utils/path";

/**
 * Persistent status bar at the bottom of the app window.
 * Three-section layout: [Left: settings + folder] [Center: <- Page ->] [Right: theme + zoom]
 */
export default function StatusBar({
	onShowShortcuts,
}: {
	onShowShortcuts?: () => void;
}) {
	const { settings, toggleTheme, zoomReset } = useSettingsStore();
	const step = useWorkflowStore((s) => s.step);
	const folder = useActionStore((s) => s.folder);
	const goToSettings = useWorkflowStore((s) => s.goToSettings);

	const isDark = settings.theme === "dark";
	const zoom = settings.zoom ?? 100;
	const footerSize = settings.footer_size ?? "medium";
	const sizeClasses =
		footerSize === "small"
			? "h-10 text-xs"
			: footerSize === "large"
				? "h-16 text-base"
				: "h-12 text-sm";
	const iconSize =
		footerSize === "small"
			? "size-3.5"
			: footerSize === "large"
				? "size-5"
				: "size-4";

	const openFolder = async (path: string) => {
		try {
			await invoke("open_file_in_os", { filePath: path });
		} catch (err) {
			console.error("Failed to open folder:", err);
			useToastStore.getState().addToast("error", "Failed to open folder");
		}
	};

	// Determine which folder to open based on context
	const folderPath = folder ?? settings.templates_dir;
	const folderLabel = folder
		? "Open client folder"
		: settings.templates_dir
			? "Open templates folder"
			: null;

	const btnClass =
		"flex items-center gap-1 px-1.5 py-0.5 rounded hover:bg-base-content/10 hover:text-base-content/90 transition-colors";

	return (
		<footer
			className={`flex items-center px-2 border-t border-base-300 bg-base-300 text-base-content/60 shrink-0 select-none ${sizeClasses}`}
		>
			{/* Left side */}
			<div className="flex items-center gap-0.5 flex-none">
				{/* Settings */}
				<button
					type="button"
					className={btnClass}
					onClick={goToSettings}
					title="Settings"
				>
					<svg
						xmlns="http://www.w3.org/2000/svg"
						viewBox="0 0 16 16"
						fill="currentColor"
						className={iconSize}
					>
						<title>Settings</title>
						<path
							fillRule="evenodd"
							d="M6.455 1.45A.5.5 0 0 1 6.952 1h2.096a.5.5 0 0 1 .497.45l.186 1.858a4.996 4.996 0 0 1 1.466.848l1.703-.769a.5.5 0 0 1 .639.206l1.048 1.814a.5.5 0 0 1-.142.656l-1.517 1.09a5.026 5.026 0 0 1 0 1.694l1.517 1.09a.5.5 0 0 1 .142.656l-1.048 1.814a.5.5 0 0 1-.639.206l-1.703-.769c-.433.36-.928.649-1.466.848l-.186 1.858a.5.5 0 0 1-.497.45H6.952a.5.5 0 0 1-.497-.45l-.186-1.858a4.993 4.993 0 0 1-1.466-.848l-1.703.769a.5.5 0 0 1-.639-.206L1.413 9.814a.5.5 0 0 1 .142-.656l1.517-1.09a5.026 5.026 0 0 1 0-1.694l-1.517-1.09a.5.5 0 0 1-.142-.656L2.46 2.814a.5.5 0 0 1 .639-.206l1.703.769c.433-.36.928-.649 1.466-.848L6.455 1.45ZM8 10a2 2 0 1 0 0-4 2 2 0 0 0 0 4Z"
							clipRule="evenodd"
						/>
					</svg>
				</button>

				{/* Open folder */}
				{folderPath && (
					<button
						type="button"
						className={btnClass}
						onClick={() => openFolder(folderPath)}
						title={folderLabel ?? "Open folder"}
					>
						<svg
							xmlns="http://www.w3.org/2000/svg"
							viewBox="0 0 16 16"
							fill="currentColor"
							className={iconSize}
						>
							<title>Open folder</title>
							<path d="M2 3.5A1.5 1.5 0 0 1 3.5 2h2.879a1.5 1.5 0 0 1 1.06.44l1.122 1.12A1.5 1.5 0 0 0 9.62 4H12.5A1.5 1.5 0 0 1 14 5.5v1.401a2.986 2.986 0 0 0-1.5-.401h-9c-.546 0-1.059.146-1.5.401V3.5ZM2 11.5v-3A1.5 1.5 0 0 1 3.5 7h9A1.5 1.5 0 0 1 14 8.5v3a1.5 1.5 0 0 1-1.5 1.5h-9A1.5 1.5 0 0 1 2 11.5Z" />
						</svg>
					</button>
				)}

				{/* Keyboard shortcuts */}
				{onShowShortcuts && (
					<button
						type="button"
						className={btnClass}
						onClick={onShowShortcuts}
						title="Keyboard shortcuts"
					>
						<svg
							xmlns="http://www.w3.org/2000/svg"
							viewBox="0 0 16 16"
							fill="currentColor"
							className={iconSize}
						>
							<title>Keyboard shortcuts</title>
							<path
								fillRule="evenodd"
								d="M2 4.25A2.25 2.25 0 0 1 4.25 2h7.5A2.25 2.25 0 0 1 14 4.25v5.5A2.25 2.25 0 0 1 11.75 12h-7.5A2.25 2.25 0 0 1 2 9.75v-5.5Zm2 .25a.75.75 0 0 1 .75-.75h.5a.75.75 0 0 1 0 1.5h-.5A.75.75 0 0 1 4 4.5Zm3.75-.75a.75.75 0 0 0 0 1.5h.5a.75.75 0 0 0 0-1.5h-.5ZM10 4.5a.75.75 0 0 1 .75-.75h.5a.75.75 0 0 1 0 1.5h-.5A.75.75 0 0 1 10 4.5ZM4.75 6.75a.75.75 0 0 0 0 1.5h6.5a.75.75 0 0 0 0-1.5h-6.5ZM4 9.5a.75.75 0 0 1 .75-.75h6.5a.75.75 0 0 1 0 1.5h-6.5A.75.75 0 0 1 4 9.5Z"
								clipRule="evenodd"
							/>
						</svg>
					</button>
				)}
			</div>

			{/* Center: the current page */}
			<div className="flex-1 flex items-center justify-center gap-1 min-w-0">
				<span className="text-base-content/50 truncate max-w-64">
					{getStepLabel(step, folder)}
				</span>
			</div>

			{/* Right side */}
			<div className="flex items-center gap-0.5 flex-none">
				{/* Theme toggle */}
				<button
					type="button"
					className={btnClass}
					onClick={toggleTheme}
					title={isDark ? "Switch to light mode" : "Switch to dark mode"}
				>
					{isDark ? (
						<svg
							xmlns="http://www.w3.org/2000/svg"
							viewBox="0 0 16 16"
							fill="currentColor"
							className={iconSize}
						>
							<title>Light mode</title>
							<path d="M8 1a.75.75 0 0 1 .75.75v1.5a.75.75 0 0 1-1.5 0v-1.5A.75.75 0 0 1 8 1ZM10.5 8a2.5 2.5 0 1 1-5 0 2.5 2.5 0 0 1 5 0ZM12.95 4.11a.75.75 0 1 0-1.06-1.06l-1.062 1.06a.75.75 0 0 0 1.061 1.062l1.06-1.061ZM15 8a.75.75 0 0 1-.75.75h-1.5a.75.75 0 0 1 0-1.5h1.5A.75.75 0 0 1 15 8ZM11.828 11.828a.75.75 0 1 0-1.06-1.06l-1.061 1.06a.75.75 0 1 0 1.06 1.06l1.061-1.06ZM8 13.5a.75.75 0 0 1 .75.75v1.5a.75.75 0 0 1-1.5 0v-1.5A.75.75 0 0 1 8 13.5ZM4.11 12.95a.75.75 0 1 0 1.06-1.06l-1.06-1.062a.75.75 0 0 0-1.062 1.061l1.061 1.06ZM2.5 8a.75.75 0 0 1-.75.75H.25a.75.75 0 0 1 0-1.5h1.5A.75.75 0 0 1 2.5 8ZM4.11 3.05a.75.75 0 1 0-1.06 1.06l1.06 1.062a.75.75 0 0 0 1.062-1.061L4.11 3.05Z" />
						</svg>
					) : (
						<svg
							xmlns="http://www.w3.org/2000/svg"
							viewBox="0 0 16 16"
							fill="currentColor"
							className={iconSize}
						>
							<title>Dark mode</title>
							<path d="M14.438 10.148c.19-.425-.321-.787-.748-.601A5.5 5.5 0 0 1 6.453 2.31c.186-.427-.176-.938-.6-.748a6.501 6.501 0 1 0 8.585 8.586Z" />
						</svg>
					)}
				</button>

				<span className="mx-1 text-base-content/15">|</span>

				{/* Zoom controls */}
				{zoom !== 100 && (
					<button
						type="button"
						className="px-1.5 py-0.5 rounded hover:bg-base-content/10 hover:text-base-content/90 transition-colors"
						onClick={zoomReset}
						title="Reset zoom to 100%"
					>
						Reset
					</button>
				)}
				<button
					type="button"
					className="px-1 py-0.5 rounded hover:bg-base-content/10 hover:text-base-content/90 transition-colors font-mono tabular-nums"
					onClick={zoomReset}
					title="Reset zoom (Ctrl+0)"
				>
					{zoom}%
				</button>
			</div>
		</footer>
	);
}

/** Human-readable label for the current screen. */
function getStepLabel(step: string, folder: string | null): string {
	const folderName = folder ? extractFolderName(folder) : "";

	switch (step) {
		case "library":
			return "Clients";
		case "client":
			return folderName ? `Clients \u203A ${folderName}` : "Client";
		case "app-settings":
			return "Settings";
		default:
			return "";
	}
}
