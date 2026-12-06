'use client';

import { createContext, useContext, useState, type Dispatch, type ReactNode, type SetStateAction } from 'react';

type Overlay = 'guide' | 'account' | 'organization' | 'assistant' | 'search' | 'alerts' | null;
const Context = createContext<{ active: Overlay; setActive: Dispatch<SetStateAction<Overlay>> } | null>(null);

export function WorkspaceOverlayProvider({ children }: { children: ReactNode }) {
  const [active, setActive] = useState<Overlay>(null);
  return <Context.Provider value={{ active, setActive }}>{children}</Context.Provider>;
}

export function useWorkspaceOverlay() {
  const value = useContext(Context);
  if (!value) throw new Error('WorkspaceOverlayProvider is required');
  return value;
}
