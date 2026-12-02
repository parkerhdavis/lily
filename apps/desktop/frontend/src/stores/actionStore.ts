// SPDX-License-Identifier: AGPL-3.0-or-later
import { create } from "zustand";

interface ActionState {
	/** The client folder every action works on. */
	folder: string | null;
	setFolder: (folder: string | null) => void;
}

export const useActionStore = create<ActionState>((set) => ({
	folder: null,
	setFolder: (folder) => set({ folder }),
}));
