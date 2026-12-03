// SPDX-License-Identifier: AGPL-3.0-or-later
import { invoke } from "@tauri-apps/api/core";
import { pushNav, toastError, toastSuccess } from "./helpers";
import type { WorkflowSlice } from "./types";

export const createDocumentSlice: WorkflowSlice = (set, get) => ({
	loadTemplates: async (templatesDir) => {
		set({ loading: true, error: null });
		try {
			const templates = await invoke<string[]>("list_templates", {
				templatesDir,
			});
			set({ templates, loading: false });
		} catch (err) {
			set({ error: String(err), loading: false });
			toastError("Failed to load templates", err);
		}
	},

	setRequiredDocuments: async (templateRelPaths) => {
		const { workingDir, lilyFile } = get();
		if (!workingDir) return;

		const required = lilyFile?.required_documents ?? [];
		const desired = new Set(templateRelPaths);
		for (const document of required) {
			if (
				!desired.has(document.template_rel_path) &&
				!document.document_filename
			) {
				await invoke("remove_required_document", {
					workingDir,
					documentId: document.id,
				});
			}
		}
		const existing = new Set(
			required.map((document) => document.template_rel_path),
		);
		for (const templateRelPath of templateRelPaths) {
			if (!existing.has(templateRelPath)) {
				await invoke("add_required_document", {
					workingDir,
					templateRelPath,
					notes: "",
				});
			}
		}
		await get().reloadLilyFile();
	},

	addMultipleDocuments: async (templateRelPaths, _templatesDir) => {
		const { workingDir, lilyFile } = get();
		if (!workingDir) return;

		set({ loading: true, error: null });
		try {
			const existing = (lilyFile?.required_documents ?? []).map(
				(document) => document.template_rel_path,
			);
			await get().setRequiredDocuments([
				...new Set([...existing, ...templateRelPaths]),
			]);

			pushNav(get());
			set({ step: "library", loading: false });
			toastSuccess(
				`Added ${templateRelPaths.length} document${templateRelPaths.length !== 1 ? "s" : ""} to the agent drafting queue`,
			);
		} catch (err) {
			set({ error: String(err), loading: false });
			toastError("Failed to add documents", err);
		}
	},

	openDocument: async (filename, _templateRelPath) => {
		const { workingDir } = get();
		if (!workingDir) return;

		set({ loading: true, error: null });
		try {
			await invoke("open_file_in_os", {
				filePath: `${workingDir}/${filename}`,
			});
			set({ loading: false });
		} catch (err) {
			set({ error: String(err), loading: false });
			toastError("Failed to open document", err);
		}
	},

	deleteDocument: async (filename) => {
		const { workingDir } = get();
		if (!workingDir) return;

		try {
			await invoke("delete_document", { workingDir, filename });
			await get().reloadLilyFile();
		} catch (err) {
			console.error("Failed to delete document:", err);
			toastError("Failed to delete document", err);
		}
	},

	newVersionDocument: async (filename) => {
		const { workingDir } = get();
		if (!workingDir) return;

		try {
			await invoke<string>("new_version_document", {
				workingDir,
				filename,
			});
			await get().reloadLilyFile();
		} catch (err) {
			console.error("Failed to create new version:", err);
			toastError("Failed to create new version", err);
		}
	},

	openTemplateFile: async (templateRelPath) => {
		const settings = (await invoke("load_settings")) as {
			templates_dir: string | null;
		};
		if (!settings.templates_dir) return;

		const fullPath = `${settings.templates_dir}/${templateRelPath}`;
		try {
			await invoke("open_file_in_os", { filePath: fullPath });
		} catch (err) {
			console.error("Failed to open template file:", err);
			toastError("Failed to open template file", err);
		}
	},
});
