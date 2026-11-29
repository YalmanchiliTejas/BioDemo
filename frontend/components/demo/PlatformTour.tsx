'use client';
import { useState } from 'react';
import Link from 'next/link';
import { ArrowLeft, ArrowRight, Check, Database, FileText, Activity, GitCompareArrows, ClipboardCheck } from 'lucide-react';
import { DeliveryPreview } from './DeliveryPreview';
import { IntakeReview, type UnitReview } from './IntakeReview';
import { PreviewPhysics } from '@/components/landing/Sections';
import { cn } from '@/lib/cn';

const steps = [
  { title: 'Bring the records together', label: 'Data intake', icon: Database, description: 'Start with records from existing systems. Inspect mapping gaps before accepting a dataset.', next: 'Review the missing unit with the source owner before publishing.' },
  { title: 'Find the batch that needs attention', label: 'Batch monitoring', icon: Activity, description: 'Compare a batch with its reference trajectory. An observed departure prompts review; it does not establish a cause.', next: 'Inspect the feed change alongside equipment and lab records.' },
  { title: 'Follow the evidence', label: 'Investigation', icon: FileText, description: 'Review supporting records, competing explanations and missing evidence in one place.', next: 'Request the pump inspection record to test the leading hypothesis.' },
  { title: 'Explore a possible change', label: 'Forecasting', icon: GitCompareArrows, description: 'Compare illustrative model scenarios. Keep assumptions and uncertainty visible.', next: 'Characterize the receiving equipment and verify its limits before engineering use.' },
  { title: 'Prepare a reviewable next step', label: 'Human review', icon: ClipboardCheck, description: 'Give the reviewer a specific proposal and the evidence needed to decide. Proposal, approval and execution remain separate.', next: 'A named reviewer must authorize any consequential action in the existing system of record.' },
];
const topics = ['CDMO Data Review', 'Batch Monitoring', 'Deviation RCA', 'Freeze-Drying Forecast', 'Human Review'];

export function PlatformTour() {
  const [active, setActive] = useState(0);
  const [unitReview, setUnitReview] = useState<UnitReview>('missing');
  const step = steps[active];
  const next = active !== 0 || unitReview === 'missing' ? step.next
    : unitReview === 'flagged' ? 'Wait for the source owner to verify the unit before publishing.'
      : 'Review the remaining records before publishing. The original workbook is unchanged.';

  return <section id="platform-tour" aria-labelledby="platform-tour-heading" className="scroll-mt-6">
      <p className="lp-eyebrow">2-Minute Platform Tour</p>
      <h2 id="platform-tour-heading" className="mt-3 font-display text-3xl font-medium tracking-tight sm:text-4xl">From scattered records to a reviewable decision.</h2>
      <p className="mt-3 max-w-3xl text-sm leading-6 text-text-secondary">Explore UP-01 at your own pace. The campaign’s records, values and forecasts are synthetic. The separate CDMO preview uses published CHO data. No connection to plant systems is required.</p>
      <div role="group" aria-label="Jump to a topic" className="mt-6 flex flex-wrap gap-2">
        {topics.map((topic, index) => <button key={topic} type="button" aria-pressed={active === index} onClick={() => setActive(index)}
          className={cn('min-h-10 rounded-pill border px-3 py-1.5 text-xs font-medium', active === index
            ? 'border-brand-teal bg-brand-teal-light text-brand-teal-dark' : 'border-border-hairline bg-surface text-text-secondary hover:border-brand-teal')}>
          {topic}
        </button>)}
      </div>
      <nav aria-label="Walkthrough steps" className="my-5 grid grid-cols-2 gap-2 sm:grid-cols-3 lg:grid-cols-5">{steps.map((s,i) => <button key={s.label} aria-current={active===i?'step':undefined} onClick={()=>setActive(i)} className={`flex items-center gap-2 rounded-lg border p-3 text-left text-sm ${active===i?'border-brand-teal bg-brand-teal-light text-brand-teal':'border-border-hairline bg-white'}`}><s.icon className="h-4 w-4 shrink-0"/><span>{i+1}. {s.label}</span></button>)}</nav>
      <section aria-label={step.label} className="overflow-hidden rounded-xl border border-border-hairline bg-white shadow-sm">
        <div className="flex flex-wrap justify-between gap-2 border-b border-border-hairline bg-surface-secondary px-6 py-3 text-xs text-text-secondary"><span>Sievance / Demo workspace / UP-01</span><span>Synthetic data · read-only preview</span></div>
        <div className="grid lg:grid-cols-[minmax(0,1fr)_244px]">
          <div className="min-w-0 p-4 sm:p-7"><h3 className="text-2xl font-medium">{step.title}</h3><p className="mt-3 max-w-2xl text-sm leading-6 text-text-secondary">{step.description}</p>
            {active === 0 && <IntakeReview status={unitReview} onReview={setUnitReview} />}
            {active === 3 && <div className="mt-6 min-w-0">
              <PreviewPhysics />
              <Link href="/case-studies/freeze-drying/#decision-example" className="mt-4 inline-flex items-center gap-2 text-sm font-medium text-brand-teal hover:underline">
                Compare schedules in the synthetic study <ArrowRight className="h-4 w-4 shrink-0" />
              </Link>
            </div>}
            {(active===1 || active===3) && <details className="mt-6 rounded-control border border-border-hairline p-3" open={active === 1} key={active}>
              <summary className="cursor-pointer text-sm font-medium text-brand-teal">{active === 1 ? 'Feed-rate chart' : 'UP-01 scenario · dissolved oxygen'}</summary>
              <div className="mt-3"><p className="text-sm font-medium">{active===1?'Batch DEMO-104 · feed rate (mL/h)':'Illustrative dissolved oxygen trajectory (%)'}</p><svg viewBox="0 0 560 240" role="img" aria-label={active===1?'Synthetic feed rate drops from 40 to 24 millilitres per hour at hour 18. Reference remains near 40.':'Illustrative baseline falls from 55 to 25 percent. Proposed scenario holds near 45 percent; this is not a validated forecast.'} className="mt-4 w-full"><path d="M40 20V200H535M40 60H535M40 130H535" fill="none" stroke="#dce5e5"/><path d={active===1?'M40 60L120 58L200 64L280 60L360 61L440 58L530 62':'M40 55L120 70L200 94L280 120L360 145L440 163L530 175'} fill="none" stroke="#94a3b8" strokeWidth="3" strokeDasharray="7 5"/><path d={active===1?'M40 62L120 61L200 64L280 62L360 130L440 138L530 135':'M40 55L120 70L200 90L280 95L360 91L440 88L530 87'} fill="none" stroke="#0e7490" strokeWidth="4"/><text x="40" y="225" fontSize="12" fill="#64748b">0 h</text><text x="275" y="225" fontSize="12" fill="#64748b">12 h</text><text x="505" y="225" fontSize="12" fill="#64748b">24 h</text></svg><p className="text-xs text-text-secondary">Teal: {active===1?'observed sample':'proposed scenario'} · Dashed: {active===1?'reference sample':'baseline scenario'}</p>{active===3&&<p className="mt-4 rounded-lg bg-surface-secondary p-4 text-xs leading-5">Assumptions: fixed oxygen demand and constant broth properties. Missing: measured broth kLa and certified equipment limits. Curves illustrate the interface; no model was executed.</p>}</div></details>}
            {active===2 && <div className="mt-8 space-y-4">{[['Observation','Feed delivery decreased at hour 18.','Historian · DEMO-104 / FEED-01'],['Hypothesis','Pump tubing wear could explain lower delivery.','Maintenance note · DEMO-WO-204'],['Counterevidence','No corresponding dissolved oxygen sensor alert.','Instrument log · DEMO-DO-02'],['Missing evidence','Pump inspection and gravimetric calibration.','Requested · not yet available']].map(row=><div key={row[0]} className="border-l-2 border-brand-teal pl-4"><p className="text-xs text-brand-teal">{row[0]}</p><p className="mt-1 text-sm">{row[1]}</p><p className="mt-1 text-xs text-text-secondary">{row[2]} · synthetic record</p></div>)}</div>}
            {active===4 && <dl className="mt-8 space-y-5 text-sm">{[['Proposal','Inspect feed pump tubing and verify delivery against calibration.'],['Rationale','The sample feed trace and maintenance note support checking the pump; a cause is not confirmed.'],['Owner','Demo process engineer'],['Status','Draft · awaiting human review'],['Outcome to check','Compare calibrated delivery with the reference range after an authorized inspection.']].map(([k,v])=><div key={k}><dt className="text-xs text-text-secondary">{k}</dt><dd className="mt-1">{v}</dd></div>)}</dl>}
          </div>
          <aside className="border-t border-border-hairline bg-surface-secondary p-6 lg:border-l lg:border-t-0"><p className="text-xs font-semibold text-brand-teal">What happens next</p><p className="mt-3 text-sm leading-6">{next}</p><div className="mt-8 flex items-start gap-2 text-xs leading-5 text-text-secondary"><Check className="mt-1 h-4 w-4 shrink-0"/>Existing MES, LIMS and QMS remain the systems of record. This preview cannot approve or execute changes.</div><Link href="/case-studies/" className="mt-8 inline-flex items-center gap-2 text-sm text-brand-teal">Explore the case studies <ArrowRight className="h-4 w-4"/></Link></aside>
        </div>
      </section>
      <div className="mt-4 flex flex-wrap items-center justify-between gap-3"><button disabled={active===0} onClick={()=>setActive(i=>i-1)} className="lp-btn lp-btn-outline px-4 disabled:opacity-40"><ArrowLeft className="h-4 w-4"/>Previous</button><p aria-live="polite" className="text-xs text-text-secondary">Step {active+1} of {steps.length}</p>{active<steps.length-1?<button onClick={()=>setActive(i=>i+1)} className="lp-btn lp-btn-primary px-4">Next <ArrowRight className="h-4 w-4"/></button>:<button onClick={() => { setActive(0); setUnitReview('missing'); }} className="lp-btn lp-btn-primary px-4">Restart walkthrough</button>}</div>
      <div hidden={active !== 0} className="mt-7"><DeliveryPreview /></div>
  </section>;
}
