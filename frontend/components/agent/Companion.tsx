'use client';

import { useEffect, useRef, useState } from 'react';
import dynamic from 'next/dynamic';
import { usePathname } from 'next/navigation';
import { ArrowUpRight, Maximize2, Minimize2, X } from 'lucide-react';
import { useCompanion, type DisplayContext } from '@/lib/companion-context';
import { useAppContext } from '@/lib/app-context';
import { SCREENS } from '@/lib/routes';
import { LoadingSkeleton } from '@/components/shell/WorkspaceStates';

const EngineeringChat = dynamic(() => import('../process/EngineeringChat').then(m => m.EngineeringChat), {
  loading: () => <LoadingSkeleton label="Opening the assistant" className="m-4 w-full" />,
});

export function Companion({ home }: { home: boolean }) {
  const { open, expanded, close, setExpanded } = useCompanion();
  const { isInspectorOpen } = useAppContext();
  const [activated, setActivated] = useState(home || open);
  const panel = useRef<HTMLElement>(null);
  const visible = home || (open && !isInspectorOpen);
  useEffect(() => { if (home || open) setActivated(true); }, [home, open]);
  useEffect(() => {
    if (visible && !home) (panel.current?.querySelector<HTMLTextAreaElement>('textarea') ?? panel.current)?.focus();
  }, [visible, home]);
  function dismiss() { close(); document.querySelector<HTMLElement>('[data-workspace-overlay-trigger=assistant]')?.focus(); }

  return <>
    <section ref={panel} hidden={!visible} aria-label="Assistant" data-testid="work-companion" id="workspace-assistant" tabIndex={-1} data-workspace-overlay={home ? undefined : 'assistant'}
      className={home ? 'companion-home' : `companion-panel ${expanded ? 'companion-panel-expanded' : ''}`}>
      {!home && <div className="flex shrink-0 items-center justify-between gap-3 border-b border-border-hairline px-5 py-3">
        <div className="flex items-center gap-2.5"><span className="companion-mark" aria-hidden /><h2 className="text-sm font-medium">Assistant</h2></div>
        <div className="flex gap-1"><button type="button" onClick={() => setExpanded(!expanded)} className="companion-icon-button" aria-label={expanded ? 'Reduce assistant' : 'Expand assistant'}>{expanded ? <Minimize2 size={15} /> : <Maximize2 size={15} />}</button><button type="button" onClick={dismiss} className="companion-icon-button" aria-label="Close assistant"><X size={17} /></button></div>
      </div>}
      <div className={home ? '' : 'flex min-h-0 flex-1 overflow-hidden'}>
        {activated && <EngineeringChat companion compact={!home} />}
      </div>
    </section>
    <SelectionAction />
  </>;
}

function SelectionAction() {
  const pathname = usePathname();
  const { show } = useCompanion();
  const { closeInspector } = useAppContext();
  const [candidate, setCandidate] = useState<{ context: DisplayContext; x: number; y: number } | null>(null);
  useEffect(() => {
    setCandidate(null);
    const read = () => {
      const selection = window.getSelection();
      if (!selection || selection.isCollapsed || !selection.rangeCount) { setCandidate(null); return; }
      const range = selection.getRangeAt(0);
      const node = range.commonAncestorContainer;
      const element = node.nodeType === Node.ELEMENT_NODE ? node as Element : node.parentElement;
      if (!element?.closest('#main') || element.closest('input, textarea, [contenteditable="true"], [data-testid="work-companion"]')) {
        setCandidate(null); return;
      }
      const text = selection.toString().trim();
      if (text.length < 3) { setCandidate(null); return; }
      const rect = range.getBoundingClientRect();
      setCandidate({
        context: { kind: 'text', label: SCREENS.find(s => s.href === pathname.replace(/\/$/, ''))?.title ?? document.title,
          page_path: pathname, captured_at: new Date().toISOString(), content: text.length > 120000
            ? text.slice(0, 119900) + '\n[Selection truncated. Highlight a smaller passage to share it in full.]' : text },
        x: Math.max(12, Math.min(window.innerWidth - 174, rect.left + rect.width / 2 - 78)),
        y: Math.max(12, Math.min(window.innerHeight - 52, rect.bottom + 8)),
      });
    };
    const key = (e: KeyboardEvent) => { if (e.key === 'Shift' || e.key.startsWith('Arrow')) read(); if (e.key === 'Escape') setCandidate(null); };
    const clear = () => setCandidate(null);
    const selectionChanged = () => { if (window.getSelection()?.isCollapsed) clear(); };
    document.addEventListener('mouseup', read);
    document.addEventListener('keyup', key);
    document.addEventListener('selectionchange', selectionChanged);
    // Scroll changes selection geometry; dismiss instead of leaving a detached action.
    window.addEventListener('scroll', clear, true);
    return () => { document.removeEventListener('mouseup', read); document.removeEventListener('keyup', key); document.removeEventListener('selectionchange', selectionChanged); window.removeEventListener('scroll', clear, true); };
  }, [pathname]);
  if (!candidate) return null;
  return <button type="button" className="selection-action" style={{ left: candidate.x, top: candidate.y }}
    onMouseDown={e => e.preventDefault()} onClick={() => { closeInspector(); show(candidate.context); setCandidate(null); window.getSelection()?.removeAllRanges(); }}>
    <span className="companion-mark" aria-hidden />Ask about this<ArrowUpRight size={14} />
  </button>;
}
