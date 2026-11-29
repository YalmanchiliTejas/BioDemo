'use client';

import { useState } from 'react';
import { cn } from '@/lib/cn';

export type UnitReview = 'missing' | 'flagged' | 'confirmed';

const statusLabels: Record<UnitReview, string> = {
  missing: '1 unit missing',
  flagged: 'Flagged for source owner',
  confirmed: 'Unit mapping confirmed',
};

export function IntakeReview({ status, onReview }: {
  status: UnitReview;
  onReview: (status: UnitReview) => void;
}) {
  const [inspecting, setInspecting] = useState(false);
  const sources = [
    { name: 'Batch records.csv', source: 'MES export · 12 batches' },
    { name: 'Process history.csv', source: 'Historian export · 48 signals' },
    { name: 'Lab results.xlsx', source: 'LIMS export · 36 samples' },
  ];

  return <div className={cn('mt-6 grid items-start gap-4', inspecting && 'md:grid-cols-[.8fr_1.2fr]')}>
    <ul className="min-w-0 space-y-2">
      {sources.map(file => <li key={file.name} className="flex flex-wrap items-center justify-between gap-2 rounded-control border border-border-hairline p-3">
        <div><p className="text-sm font-medium">{file.name}</p><p className="mt-1 text-xs text-text-secondary">{file.source}</p></div>
        {file.name === 'Lab results.xlsx'
          ? <button type="button" aria-expanded={inspecting} aria-controls="lab-source-inspection"
            onClick={() => setInspecting(open => !open)}
            className={cn('min-h-9 rounded-pill px-3 py-1 text-left text-xs font-medium underline underline-offset-2',
              status === 'confirmed' ? 'bg-brand-teal-light text-brand-teal-dark' : 'bg-status-warning-bg text-amber-900')}>
            {statusLabels[status]}
          </button>
          : <span className="text-xs text-brand-teal">Mapped</span>}
      </li>)}
    </ul>
    <section id="lab-source-inspection" hidden={!inspecting} aria-labelledby="lab-source-heading" className="min-w-0 rounded-control border border-border-hairline bg-canvas p-4">
      <h3 id="lab-source-heading" className="text-sm font-semibold">Inspect the source</h3>
      <p className="mt-2 text-xs leading-5 text-text-secondary">Lab results.xlsx · worksheet excerpt based on synthetic LIMS record QC-948.</p>
      {/* The result and expected unit come from QC-948. The worksheet and blank unit cell are staged for the tour. */}
      <div className="mt-3 overflow-x-auto rounded-control border border-border-hairline bg-surface">
        <table className="w-full border-collapse text-left text-xs">
          <caption className="sr-only">Synthetic worksheet excerpt with missing unit cell D2</caption>
          <thead className="bg-surface-secondary text-text-secondary">
            <tr>{['A · Record', 'B · Test', 'C · Result', 'D · Unit'].map(header => <th key={header} scope="col" className="px-2 py-2 font-medium">{header}</th>)}</tr>
          </thead>
          <tbody><tr className="border-t border-border-hairline">
            <th scope="row" className="whitespace-nowrap px-2 py-2 font-medium">QC-948</th><td className="px-2 py-2">HPLC harvest titer</td><td className="px-2 py-2 tabular-nums">3.42</td>
            <td className="bg-status-warning-bg px-2 py-2 font-medium text-amber-900">Empty</td>
          </tr></tbody>
        </table>
      </div>
      <p className="mt-3 text-xs leading-5 text-text-secondary">Cell D2 is blank. The linked synthetic LIMS record reports harvest titer in g/L. Review before applying that unit to the imported value.</p>
      <div className="mt-4 flex flex-wrap gap-2">
        <button type="button" disabled={status === 'flagged'} onClick={() => onReview('flagged')} className="rounded-control border border-border-strong px-3 py-2 text-xs font-medium hover:bg-surface disabled:opacity-60">Flag for source owner</button>
        <button type="button" disabled={status === 'confirmed'} onClick={() => onReview('confirmed')} className="rounded-control bg-brand-teal px-3 py-2 text-xs font-medium text-white hover:bg-brand-teal-dark disabled:opacity-60">Confirm unit mapping</button>
      </div>
      <p role="status" className="mt-3 text-xs leading-5 text-text-secondary">
        {status === 'flagged' ? 'Flag saved in this preview. No message was sent.'
          : status === 'confirmed' ? 'The preview now reads 3.42 g/L. D2 stays blank in the source.'
          : 'Actions apply to this preview only.'}
      </p>
    </section>
  </div>;
}
