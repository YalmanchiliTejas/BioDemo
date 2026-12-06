'use client';

import { useCallback, useEffect, type ReactNode } from 'react';
import { usePathname } from 'next/navigation';
import { TopHeader } from './TopHeader';
import { QuickFind } from './QuickFind';
import { Inspector } from './Inspector';
import { useAppContext } from '@/lib/app-context';
import { useAgent } from '@/lib/agent/agent-context';
import { AgentComposerModal } from '../agent/AgentComposerModal';
import { Companion } from '../agent/Companion';
import { CompanionProvider, useCompanion } from '@/lib/companion-context';
import { WorkspaceTutorial } from './WorkspaceTutorial';
import { Sidebar } from './Sidebar';
import { DemoBanner } from './DemoBanner';
import { WorkspaceProvider } from '@/lib/workspace-context';
import { WorkspaceOverlayProvider, useWorkspaceOverlay } from '@/lib/workspace-overlays';
import { TutorialProvider, useTutorial } from '@/lib/tutorial-context';

export function AppShell({ children }: { children: ReactNode }) {
  return <WorkspaceProvider><WorkspaceOverlayProvider><TutorialProvider><CompanionProvider><WorkspaceShell>{children}</WorkspaceShell></CompanionProvider></TutorialProvider></WorkspaceOverlayProvider></WorkspaceProvider>;
}

function WorkspaceShell({ children }: { children: ReactNode }) {
  const pathname = usePathname();
  const { closeInspector, sidePaneTab, isInspectorOpen } = useAppContext();
  const { pinned } = useAgent();
  const { open, show, close, setView } = useCompanion();
  const guide = useTutorial();
  const { active, setActive } = useWorkspaceOverlay();
  const home = pathname.replace(/\/$/, '') === '/home';
  const askAssistant = useCallback(() => {
    if (home) {
      setView('chat');
      setActive(null);
      requestAnimationFrame(() => document.querySelector<HTMLTextAreaElement>('[data-testid="engineering-chat"] textarea')?.focus());
      return;
    }
    closeInspector(); show();
  }, [home, closeInspector, show, setActive, setView]);

  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      if ((e.metaKey || e.ctrlKey) && e.key.toLowerCase() === 'k') {
        e.preventDefault();
        setActive(value => value === 'search' ? null : 'search');
      }
      if ((e.metaKey || e.ctrlKey) && e.key.toLowerCase() === 'j') {
        e.preventDefault();
        if (open && !home) close();
        else askAssistant();
      }
    };
    window.addEventListener('keydown', onKey);
    return () => window.removeEventListener('keydown', onKey);
  }, [open, close, home, askAssistant, setActive]);

  useEffect(() => {
    if (!active || active === 'search') return;
    const outside = (event: PointerEvent) => {
      if (event.target instanceof Element) {
        if (event.target.closest(`[data-workspace-overlay="${active}"]`)) return;
        if (active === 'guide' && event.target.closest('.guide-target')) return;
      }
      setActive(value => value === active ? null : value);
    };
    const escape = (event: KeyboardEvent) => {
      if (event.key !== 'Escape' || event.defaultPrevented) return;
      event.preventDefault();
      setActive(null);
      document.querySelector<HTMLElement>(`[data-workspace-overlay-trigger="${active}"]`)?.focus({ preventScroll: true });
    };
    document.addEventListener('pointerdown', outside);
    document.addEventListener('keydown', escape);
    return () => {
      document.removeEventListener('pointerdown', outside);
      document.removeEventListener('keydown', escape);
    };
  }, [active, setActive]);

  // A route change closes transient panels so the new screen starts clean.
  useEffect(() => {
    if (!(isInspectorOpen && sidePaneTab === 'AGENT' && pinned)) closeInspector();
    setActive(value => value === 'guide' || value === 'assistant' ? value : null);
    if (!window.location.hash) document.getElementById('main')?.scrollTo(0, 0);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [pathname]);

  return (
    <div className="workspace-app">
      <a href="#main" className="sr-only focus:not-sr-only focus:absolute focus:z-[100] focus:top-2 focus:left-2 focus:bg-surface focus:px-3 focus:py-2 focus:rounded">Skip to content</a>
      <Sidebar />
      <div className="workspace-main-column">
        <TopHeader onSearch={() => setActive('search')} onAssistant={askAssistant} home={home} />
        <DemoBanner />
        <div className="workspace-content-row">
        <main id="main" className={`workspace-main ${home ? 'assistant-page' : ''}`}>
          {children}
          <Companion home={home} />
        </main>
        <Inspector />
        </div>
      </div>
      <WorkspaceTutorial />
      <QuickFind open={active === 'search'} onClose={() => setActive(value => value === 'search' ? null : value)} onGuide={() => guide.open()} onAssistant={askAssistant} />
      <AgentComposerModal />
    </div>
  );
}
