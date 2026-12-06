'use client';

import { useState } from 'react';
import { Check } from 'lucide-react';
import { cn } from '@/lib/cn';

function OctoberDelivery() {
  const parts = [{ label: 'Measurements', n: 1843, cls: 'bg-brand-teal' }, { label: 'Identifiers', n: 596, cls: 'bg-[#67c4ce]' }, { label: 'Flagged for review', n: 116, cls: 'bg-amber-400' }];
  return (
    <div>
      <div className="flex flex-wrap items-center justify-between gap-2"><p className="lp-mini-label">October delivery · 2,555 source elements</p><span className="text-[11px] text-brand-teal">real CHO data</span></div>
      <div className="mt-5 flex h-3 overflow-hidden rounded-full bg-surface-secondary">
        {parts.map(p => <span key={p.label} className={p.cls} style={{ flexGrow: p.n, flexBasis: 0 }} />)}
      </div>
      <div className="mt-4 divide-y divide-border-hairline text-[12.5px]">
        {parts.map(p => <p key={p.label} className="flex items-center justify-between py-2.5 text-text-secondary"><span className="flex items-center gap-2.5"><span className={cn('h-2.5 w-2.5 rounded-full', p.cls)} />{p.label}</span><span className="tabular-nums text-ink">{p.n.toLocaleString('en-US')}</span></p>)}
        <p className="flex items-center justify-between py-2.5 text-text-secondary"><span className="flex items-center gap-2.5"><Check className="h-3.5 w-3.5 text-brand-teal" />Unaccounted for</span><span className="tabular-nums text-ink">0</span></p>
        <p className="flex flex-wrap items-center justify-between gap-x-3 py-2.5 text-text-secondary"><span>pH 7.033 · CHO-004-R01 · 0 h</span><span className="text-brand-teal">xlsx · Process data!C2</span></p>
      </div>
    </div>
  );
}

export function DeliveryPreview() {
  const [changed, setChanged] = useState(false);
  const [confirmed, setConfirmed] = useState(false);

  return <section className="lp-preview-card" aria-label="CDMO delivery review preview">
    <div className="flex flex-wrap items-center justify-between gap-2">
      <h3 className="text-sm font-semibold">Delivery layout</h3>
      <a className="text-xs text-brand-teal underline underline-offset-2" href="https://doi.org/10.5281/zenodo.20829178">Zenodo 20829178 · CC BY 4.0</a>
    </div>
    <div role="group" aria-label="Layout change" className="mb-5 mt-3 flex flex-wrap gap-2">
      {[
        { changed: false, label: 'October delivery (standard layout)' },
        { changed: true, label: 'November delivery (layout changed + injected defect)' },
      ].map(option => <button key={option.label} type="button" aria-pressed={changed === option.changed}
        className={cn('min-h-10 rounded-control border px-3 py-2 text-left text-xs font-medium', changed === option.changed
          ? 'border-brand-teal bg-brand-teal-light text-brand-teal-dark' : 'border-border-hairline text-text-secondary hover:border-brand-teal')}
        onClick={() => setChanged(option.changed)}>{option.label}</button>)}
    </div>
    <p role="status" className="mb-4 text-sm font-semibold tabular-nums text-ink">
      {changed ? (confirmed ? '99.7% matched after one confirmation' : '0.47% matched before confirmation') : '1,843 / 1,843 matched · 8 files'}
    </p>
    {changed ? <div className="space-y-3">
      <div className="rounded-control border border-border-hairline bg-canvas p-3 text-xs leading-5">
        <p className="break-words font-medium">Northfield_November_process_trends.xlsx · Process data</p>
        <p className="mt-2 flex flex-wrap items-center gap-2 text-text-secondary">
          <span>E1 · Temperature (°C)</span><span aria-hidden="true">→</span>
          <mark className="rounded bg-status-warning-bg px-1.5 py-0.5 text-amber-800">C1 · Temp (°C)</mark>
        </p>
        <p className="mt-2 text-text-secondary">The heading moved from column E to C and was renamed.</p>
      </div>
      <div className="rounded-control border border-amber-200 bg-status-warning-bg p-3 text-xs leading-5 text-amber-900">
        <strong>Injected defect · conflicting duplicate glucose</strong>
        <p>November LIMS export, rows 18–19. Sample S-007-R02-03 is listed at both 7.137 and 7.387 g/L. The conflict remains open after remapping.</p>
      </div>
      <button type="button" className="lp-btn lp-btn-primary px-4 disabled:opacity-60" onClick={() => setConfirmed(true)} disabled={confirmed}>
        {confirmed ? 'Remapping confirmed' : 'Confirm remapping'}
      </button>
      <p className="text-xs leading-5 text-text-secondary">This preview replays a recorded result. No file or workspace is changed.</p>
    </div> : <OctoberDelivery />}
  </section>;
}
