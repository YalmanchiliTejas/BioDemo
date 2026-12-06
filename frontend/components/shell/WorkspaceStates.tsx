import type { ReactNode } from 'react';
import type { LucideIcon } from 'lucide-react';
import { cn } from '@/lib/cn';

export function LoadingSkeleton({ label, compact = false, className }: { label: string; compact?: boolean; className?: string }) {
  return <div role="status" className={cn(compact ? 'block' : 'space-y-3 rounded-card border border-border-hairline bg-surface p-5', className)}>
    <span className="sr-only">{label}</span>
    <span aria-hidden="true" className="block h-3 w-24 max-w-full rounded bg-slate-200 motion-safe:animate-pulse" />
    {!compact && <>
      <span aria-hidden="true" className="block h-3 w-full max-w-lg rounded bg-slate-100 motion-safe:animate-pulse" />
      <span aria-hidden="true" className="block h-3 w-4/5 max-w-sm rounded bg-slate-100 motion-safe:animate-pulse" />
    </>}
  </div>;
}

export function EmptyState({ title, description, action, icon: Icon }: {
  title: string; description?: ReactNode; action?: ReactNode; icon?: LucideIcon;
}) {
  return <section className="rounded-card border border-border-hairline bg-surface px-5 py-9 text-center">
    {Icon && <span className="mx-auto mb-3 grid h-10 w-10 place-items-center rounded-control bg-surface-secondary text-brand-teal-dark"><Icon size={19} aria-hidden="true" /></span>}
    <h2 className="font-display text-lg font-semibold text-ink">{title}</h2>
    {description && <p className="mx-auto mt-2 max-w-lg text-sm leading-6 text-text-secondary">{description}</p>}
    {action && <div className="mt-4 flex flex-wrap justify-center gap-2">{action}</div>}
  </section>;
}
