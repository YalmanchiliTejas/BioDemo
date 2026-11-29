'use client';

import type { KeyboardEvent } from 'react';
import { cn } from '@/lib/cn';

export function PreviewTabs({ id, label, options, active, onSelect }: {
  id: string;
  label: string;
  options: readonly string[];
  active: number;
  onSelect: (index: number) => void;
}) {
  function onKeyDown(event: KeyboardEvent<HTMLButtonElement>, index: number) {
    const last = options.length - 1;
    const destinations: Record<string, number> = {
      ArrowLeft: index === 0 ? last : index - 1,
      ArrowRight: index === last ? 0 : index + 1,
      Home: 0,
      End: last,
    };
    const next = destinations[event.key];
    if (typeof next !== 'number') return;
    event.preventDefault();
    onSelect(next);
    document.getElementById(`${id}-tab-${next}`)?.focus();
  }

  return <div role="tablist" aria-label={label} className="flex flex-wrap gap-2">
    {options.map((option, index) => <button
      key={option}
      type="button"
      id={`${id}-tab-${index}`}
      role="tab"
      aria-selected={active === index}
      aria-controls={`${id}-panel-${index}`}
      tabIndex={active === index ? 0 : -1}
      onClick={() => onSelect(index)}
      onKeyDown={event => onKeyDown(event, index)}
      className={cn('min-h-10 rounded-control border px-3 py-2 text-left text-xs font-medium', active === index
        ? 'border-brand-teal bg-brand-teal-light text-brand-teal-dark'
        : 'border-border-hairline bg-surface text-text-secondary hover:border-brand-teal')}
    >{option}</button>)}
  </div>;
}
