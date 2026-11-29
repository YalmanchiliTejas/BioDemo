'use client';

import { useState } from 'react';
import Link from 'next/link';
import { ArrowRight, FileSpreadsheet, Link2, MessageSquare } from 'lucide-react';
import { PreviewTabs } from './PreviewTabs';

const features = [
  {
    label: 'Delivery verification', icon: FileSpreadsheet, title: 'Review the delivery',
    body: 'Bring spreadsheets, LIMS exports and certificates together. Review mapping gaps and conflicting values before accepting the data.',
    items: ['Process trend workbook', 'LIMS export', 'Certificates of analysis'],
  },
  {
    label: 'Source-linked evidence', icon: Link2, title: 'Trace a value to its source',
    body: 'Open the source file and cell for a measurement. See what was accepted, what needs review and what is still missing.',
    items: ['Original file', 'Worksheet and cell', 'Review decision'],
  },
  {
    label: 'Assistant Q&A', icon: MessageSquare, title: 'Ask about a verified delivery',
    body: 'Share an accepted delivery with the assistant and ask a batch or process question with the evidence in view.',
    items: ['Verified dataset', 'Batch question', 'Source references'],
  },
];

export function HeroTour() {
  const [active, setActive] = useState(0);

  return <section className="border-b border-border-hairline bg-white px-6 pb-14 pt-28 sm:pb-20 sm:pt-36">
    <div className="mx-auto grid max-w-6xl items-center gap-10 lg:grid-cols-[1.15fr_1fr] lg:gap-16">
      <div>
        <p className="lp-eyebrow text-brand-teal">Working Now · CDMO Deliveries</p>
        <h1 className="mt-5 font-display text-[40px] font-light leading-[1.06] tracking-[-0.03em] text-ink sm:text-[56px] xl:text-[62px]">
          Verify the data your CDMO sends.
        </h1>
        <p className="mt-5 max-w-xl text-[15.5px] leading-relaxed text-text-secondary sm:text-[17px]">
          Check extracted values against the original files, resolve gaps, and ask the assistant questions grounded in the verified delivery.
        </p>
        <div className="mt-8 flex flex-wrap gap-3">
          <Link href="/demo/" className="lp-btn lp-btn-primary">Try interactive demo<ArrowRight className="h-4 w-4" /></Link>
          <a href="#platform" className="lp-btn lp-btn-outline">See how it works</a>
        </div>
      </div>
      <div className="min-w-0 rounded-xl border border-border-hairline bg-canvas p-5 sm:p-7">
        <PreviewTabs id="delivery-overview" label="CDMO delivery workflow" options={features.map(feature => feature.label)} active={active} onSelect={setActive} />
        {features.map(({ icon: Icon, label, title, body, items }, index) => <div key={label}
          id={`delivery-overview-panel-${index}`} role="tabpanel" aria-labelledby={`delivery-overview-tab-${index}`}
          hidden={active !== index} tabIndex={0} className="pt-6">
          <Icon aria-hidden="true" className="h-5 w-5 text-brand-teal" />
          <h2 className="mt-3 font-display text-2xl font-light text-ink">{title}</h2>
          <p className="mt-2 text-sm leading-6 text-text-secondary">{body}</p>
          <ul className="mt-5 divide-y divide-border-hairline border-y border-border-hairline text-sm text-text-secondary">
            {items.map(item => <li key={item} className="py-2.5">{item}</li>)}
          </ul>
        </div>)}
      </div>
    </div>
  </section>;
}
