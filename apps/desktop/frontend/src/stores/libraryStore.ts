// SPDX-License-Identifier: AGPL-3.0-or-later
import { create } from "zustand";

interface LibraryState {
	/** The library root the client overview reads. It lives outside the page
	 *  so switching screens keeps the same root selected. */
	root: string | null;
	setRoot: (root: string | null) => void;
}

export const useLibraryStore = create<LibraryState>((set) => ({
	root: null,
	setRoot: (root) => set({ root }),
}));
