'use client';

import { useState } from 'react';
import Link from 'next/link';
import { ArrowDown, ArrowDownToLine, ArrowRight, ChevronDown, ExternalLink } from 'lucide-react';
import data from '@/data/lyo-study.json';
import { agentArms, Bars, BudgetChart, Figure, format, OutcomeChart, eyebrow, type Cohort, type Task } from './LyoCharts';
import { LyoModelMath } from './LyoModelMath';
import { DecisionTemperatureChart } from './DecisionTemperatureChart';

const base='/case-study-results/freeze-drying/';
const followup = data.cohorts.sensitivity.groups;
const outcomes = [
  { key: 'completed', label: 'Valid submissions' },
  { key: 'feasible_selections', label: 'Feasible choices' },
  { key: 'unsafe_selections', label: 'Unsafe choices' },
] as const;

export default function FreezeDryingStudy() {
  const [cohort,setCohort]=useState<Cohort>('sensitivity');
  const [task,setTask]=useState<Task>('forecast');
  const study=data.cohorts[cohort];
  const groups=study.groups;
  const errors=study.errors[task];
  const maximum=Math.max(1,...agentArms.map(a=>errors.mean[a.key]??0));
  const original=cohort==='primary';
  return <article data-testid="freeze-drying-study">
    <header className="border-b border-border-strong pb-8">
      <div className="flex flex-wrap items-center gap-2 text-[11px]"><span className="rounded-full border border-brand-teal/20 bg-brand-teal-light px-3 py-1 font-medium text-brand-teal">Freeze-drying</span><span className="text-text-secondary">{data.date} · {data.classification}</span></div>
      <div className="mt-6 grid gap-7 lg:grid-cols-[1.2fr_1fr] lg:items-center">
        <div><h1 className="max-w-2xl font-display text-4xl font-medium leading-[1.12] tracking-[-.04em] sm:text-5xl">A physical model.<br/>More usable decisions.</h1><p className="mt-5 max-w-xl text-base leading-7 text-text-secondary">In the synthetic follow-up, the agent made more feasible recommendations with the prepared freeze-drying model. Both arms still made an unsafe choice.</p></div>
        <div className="rounded-xl border border-border-hairline bg-surface p-4 sm:p-5" data-testid="lyo-headline">
          <p className={eyebrow}>30-second takeaway</p>
          <table className="mt-2 w-full text-left text-xs leading-5">
            <caption className="pb-2 text-left text-text-secondary">Follow-up · same six cases, two tasks per case</caption>
            <thead><tr className="border-b border-border-strong">
              <th scope="col" className="py-2 pr-2">Outcome</th>
              {agentArms.map(arm => <th key={arm.key} scope="col" className="py-2 pl-2 text-right">{arm.label}</th>)}
            </tr></thead>
            <tbody>{outcomes.map(outcome => <tr key={outcome.key} className="border-b border-border-hairline last:border-0">
              <th scope="row" className="py-2 pr-2 font-medium">{outcome.label}</th>
              {agentArms.map(arm => {
                const armResults = followup[arm.key].all;
                return <td key={arm.key} className="py-2 pl-2 text-right tabular-nums">{armResults[outcome.key]}/{armResults.planned}</td>;
              })}
            </tr>)}</tbody>
          </table>
        </div>
      </div>
      <p className="mt-6 border-t border-border-hairline pt-4 text-xs leading-5 text-text-secondary"><strong className="font-semibold text-amber-800">One unsafe choice in each follow-up arm.</strong> The simulation shares physical assumptions with the model. Real manufacturing benefit is unproven.</p>
      <p className="mt-3 max-w-3xl text-xs leading-5 text-text-secondary">The headline uses a post-hoc motivated follow-up on reused cases. Budget, wall time and final-turn submission policy changed together.</p>
    </header>
    <nav aria-label="Freeze-drying study sections" className="my-6 flex flex-wrap gap-x-6 gap-y-3 text-xs font-medium text-text-secondary">{[['results','Results'],['budget','Budget sensitivity'],['decision-example','A decision in detail'],['model-math','Model & mathematics'],['evidence','Evidence & downloads']].map(([id,label])=><a key={id} href={`#${id}`} className="hover:text-brand-teal hover:underline">{label}</a>)}</nav>

    <section id="results" aria-labelledby="results-heading" className="scroll-mt-6">
      <div className="mb-5 flex flex-wrap items-end justify-between gap-5"><div><p className={eyebrow}>Agent vs. agent + revised model</p><h2 id="results-heading" className="mt-2 font-display text-2xl font-medium tracking-tight">Explore the measured outcomes</h2></div><a href="#model-math" className="inline-flex items-center gap-2 text-xs font-semibold text-brand-teal">How the model works <ArrowDown size={14}/></a></div>
      <div className="mb-6 rounded-xl border border-border-hairline bg-surface p-4 sm:p-5">
        <div role="group" aria-label="Experiment protocol" className="flex flex-wrap gap-2">{(['sensitivity','primary'] as const).map(value=><button key={value} type="button" aria-pressed={cohort===value} onClick={()=>setCohort(value)} className={`rounded-lg border px-4 py-2.5 text-xs font-medium transition-colors ${cohort===value?'border-brand-teal bg-brand-teal text-white':'border-border-strong text-text-secondary hover:border-brand-teal'}`}>{value==='sensitivity'?'Follow-up · 6 cases':'Original · 24 cases'}</button>)}</div>
        <div aria-live="polite" className="mt-4 text-xs leading-6 text-text-secondary"><strong className="text-text-primary">{study.cases} cases × 2 tasks = {groups.A.all.planned} sessions per arm.</strong> {study.model_calls} model calls, {study.wall_seconds} seconds and {study.tool_calls} tool calls per session. {original?'Frozen primary experiment; no submission-only final turn.':'Same six cases reused; the final model turn requests submission only. Both arms receive the changed policy.'}</div>
      </div>
      <div className="grid gap-5 lg:grid-cols-2">
        <Figure title="What happened to every session" description="Each square is one session. All outcomes stay in the denominator." note={original?'44 of 48 unassisted sessions lacked a valid submission, including one infrastructure failure. The large gap depends on this restrictive workflow budget.':'Four unassisted sessions lacked a valid submission: two no-submission outcomes and two timeouts. Both arms made one unsafe choice.'}><OutcomeChart cohort={cohort}/></Figure>
        <Figure title="Could the agent deliver an answer?" description="Submission means a valid structured answer, not a correct forecast or a safe action." note="The unassisted agent has numerical Python and can build its own simulator. A prepared model avoids spending its limited turns constructing one."><Bars max={groups.A.all.planned} unit="sessions" rows={agentArms.map(a=>({label:a.label,value:groups[a.key].all.completed,detail:`${groups[a.key].all.completed}/${groups[a.key].all.planned} submitted`,color:a.color}))}/><div className="mt-6 flex flex-wrap gap-2 text-[11px] text-text-secondary"><span className="rounded-md bg-canvas px-3 py-2">Same AI: {data.model}</span><span className="rounded-md bg-canvas px-3 py-2">Same available process evidence</span></div></Figure>
      </div>
      <div className="mt-5">
        <Figure title="Prediction accuracy, on the same cases" description="Mean absolute error in KEEP primary-drying completion time. Lower is better." note={<>{errors.common_predictions} of {study.cases} cases had numerical predictions from both arms for this task. This is a conditional comparison on that intersection, not accuracy across all cases. {errors.common_predictions<3?'The very small shared set does not support a general accuracy claim.':''}</>}>
          <div className="grid gap-7 md:grid-cols-[.8fr_1.2fr]"><div><div role="group" aria-label="Prediction task" className="flex flex-wrap gap-2">{(['forecast','pretransfer'] as const).map(value=><button key={value} type="button" aria-pressed={task===value} onClick={()=>setTask(value)} className={`rounded-md border px-3 py-2 text-xs font-medium ${task===value?'border-brand-teal bg-brand-teal-light text-brand-teal':'border-border-hairline text-text-secondary'}`}>{value==='forecast'?'After 6 h of observations':'Before transfer'}</button>)}</div><p className="mt-4 text-xs leading-6 text-text-secondary">{task==='forecast'?'The model tool fits heat-transfer and resistance multipliers from early receiving data.':'Only source characterization is available. Unknown receiving shifts cannot be inferred from data the agents never receive.'}</p><dl className="mt-5 space-y-2 text-xs">{agentArms.map(a=><div key={a.key} className="flex flex-wrap justify-between gap-2"><dt className="text-text-secondary">{a.label} · prediction coverage</dt><dd className="font-semibold tabular-nums">{groups[a.key][task].completion_predictions}/{groups[a.key][task].completion_eligible}</dd></div>)}</dl></div><div data-testid="lyo-error-chart"><Bars max={Math.ceil(maximum)} unit="hours" rows={agentArms.map(a=>({label:a.label,value:errors.mean[a.key]??0,detail:`${format(errors.mean[a.key]??0)} h · ${errors.common_predictions} shared cases`,color:a.color}))}/></div></div>
          <details className="mt-6 text-xs"><summary className="cursor-pointer font-medium text-brand-teal underline underline-offset-4">Inspect the paired prediction errors</summary><div className="mt-3 overflow-x-auto"><table className="w-full text-left text-xs"><caption className="sr-only">Absolute errors on common numerical predictions, in hours</caption><thead><tr>{['Case','Agent error (h)','Agent + revised model error (h)'].map(h=><th key={h} scope="col" className="border-b border-border-strong py-3 pr-4 font-medium">{h}</th>)}</tr></thead><tbody>{errors.points.map(p=><tr key={p.case_id} className="border-b border-border-hairline"><th scope="row" className="py-3 pr-4 font-mono text-[10px] font-normal">{p.case_id}</th><td className="py-3 pr-4 tabular-nums">{format(p.A,3)}</td><td className="py-3 tabular-nums">{format(p.C,3)}</td></tr>)}</tbody></table></div></details>
        </Figure>
      </div>
    </section>

    <section id="budget" className="mt-12 scroll-mt-6" aria-labelledby="budget-heading"><p className={eyebrow}>Checking the comparison itself</p><h2 id="budget-heading" className="mb-5 mt-2 font-display text-2xl font-medium tracking-tight">More time changes the story</h2><Figure title="Same six cases. A changed workflow." description="Completed submissions across both tasks, out of 12 per arm. This chart always uses the same six-case subset." note="The no-model-tool completion gap narrowed. More calls, more wall time and a submission-only final turn changed together; this cannot isolate a pure budget effect. One run per arm is exploratory evidence."><div className="mb-2 flex flex-wrap gap-5 text-xs text-text-secondary">{agentArms.map(a=><span key={a.key}><i className="mr-2 inline-block h-2.5 w-2.5 rounded-full" style={{background:a.color}}/>{a.label}</span>)}</div><div className="mx-auto max-w-2xl"><BudgetChart/></div></Figure></section>

    <section id="decision-example" className="mt-12 scroll-mt-6" aria-labelledby="example-heading">
      <p className={eyebrow}>One decision, opened up · LYO-8f799557ef</p>
      <h2 id="example-heading" className="mt-2 font-display text-2xl font-medium tracking-tight">A tiny nominal margin changed the proposal</h2>
      <p className="mb-5 mt-3 max-w-2xl text-sm leading-6 text-text-secondary">The revised model predicted only 0.018°C of margin on KEEP. The agent chose a slower shelf schedule with about 1.05°C of predicted margin. The hidden simulation found that choice feasible.</p>
      <Figure title="The hottest vial still drying" description="Hidden reference trajectories for an illustrative primary-study case. The chart shows simulated reference outcomes. The margins above come from the agent’s model." note="Case LYO-8f799557ef was selected after scoring to explain a decision. KEEP crosses the limit at 30.5 h. The chosen alternative finishes at 40.08 h versus 37.28 h for KEEP. The reference shares physical assumptions with the predictor. Margins in the chart use the hottest saved sample.">
        <DecisionTemperatureChart />
        <a href={base+'illustrative-case.json'} download className="mt-3 flex w-fit items-center gap-2 text-xs font-semibold text-brand-teal hover:underline"><ArrowDownToLine size={14} className="shrink-0" />Read the saved submissions and reference outcomes</a>
        <div className="mt-5 grid gap-4 border-t border-border-hairline pt-4 sm:grid-cols-2">
          <div><p className="text-xs font-semibold">The decision trade-off</p><p className="mt-1 text-xs leading-5 text-text-secondary">The agent traded completion time for a larger nominal temperature margin. The fastest nominal model-only choice failed the hidden constraint.</p></div>
          <div><p className="text-xs font-semibold text-amber-800">Unsupported uncertainty</p><p className="mt-1 text-xs leading-5 text-text-secondary">Its ±4–6 h uncertainty estimate was unsupported. Normalized calibration RMS is dimensionless. A feasible choice does not validate the reasoning.</p></div>
        </div>
      </Figure>
    </section>

    <LyoModelMath/>

    <section id="evidence" className="mt-14 scroll-mt-6" aria-labelledby="evidence-heading"><p className={eyebrow}>Trace the result</p><h2 id="evidence-heading" className="mt-2 font-display text-2xl font-medium tracking-tight">The evidence behind the graphs</h2>
      <details className="group mt-6 rounded-xl border border-border-hairline bg-surface"><summary className="flex cursor-pointer list-none justify-between gap-4 p-5 text-sm font-semibold [&::-webkit-details-marker]:hidden">Does the agent add value beyond the revised model alone?<ChevronDown size={18} className="shrink-0 transition-transform group-open:rotate-180"/></summary><div className="border-t border-border-hairline p-5 text-xs leading-6 text-text-secondary"><p>These deterministic controls help separate the value of the model from the value of an agent choosing how to use it. They follow the selected protocol’s cases. A small difference is not proof of a general agent advantage.</p><div className="mt-4 overflow-x-auto"><table className="w-full text-left text-xs"><caption className="sr-only">Feasible choices: revised model selector versus agent plus revised model</caption><thead><tr>{['Task','Revised model-only','Agent + revised model'].map(h=><th className="border-b border-border-strong py-3 pr-4" scope="col" key={h}>{h}</th>)}</tr></thead><tbody>{(['forecast','pretransfer'] as const).map(t=><tr className="border-b border-border-hairline" key={t}><th className="py-3 pr-4 font-medium" scope="row">{t==='forecast'?'After 6 h':'Before transfer'}</th><td className="py-3 pr-4">{study.model_only_C[t].feasible_selections}/{study.cases}</td><td className="py-3">{groups.C[t].feasible_selections}/{study.cases}</td></tr>)}</tbody></table></div></div></details>
      <div className="mt-5 grid gap-x-8 sm:grid-cols-2">{[
        ['primary-brief.pdf','Primary study · PDF'],['sensitivity-brief.pdf','Follow-up study · PDF'],
        ['primary-per-case.csv','All primary outcomes · CSV'],['sensitivity-per-case.csv','All follow-up outcomes · CSV'],
        ['comparison.json','Chart data & source hashes · JSON'],['budget-comparison.md','Same-case budget comparison'],
        ['model.py','Revised mechanistic model · Python'],['manifest.json','Download checksums · JSON'],
      ].map(([file,label])=><a key={file} href={base+file} download className="flex items-center justify-between gap-4 border-b border-border-hairline py-4 text-xs font-medium text-text-secondary hover:text-brand-teal">{label}<ArrowDownToLine size={16} className="shrink-0"/></a>)}</div>
      <p className="mt-5 text-xs leading-6 text-text-secondary">The complete reports retain the original-model arm and other controls. <a href={base+'primary-report.md'} className="font-medium text-brand-teal underline">Primary report</a> · <a href={base+'sensitivity-report.md'} className="font-medium text-brand-teal underline">Follow-up report</a> · <a href="https://github.com/YalmanchiliTejas/BioDemo/issues/1" target="_blank" rel="noreferrer" className="inline-flex items-center gap-1 font-medium text-brand-teal underline">Frozen protocols & research record <ExternalLink size={12}/></a></p>
      <div className="mt-8 border-y border-border-strong py-6"><h3 className="text-sm font-semibold">The next test: independent laboratory transfer data</h3><p className="mt-2 max-w-3xl text-sm leading-6 text-text-secondary">Characterize source and receiving equipment, hold receiving runs out of calibration, and freeze decision criteria before unblinding. Measure prediction error, missed warnings, false alarms, unsafe suggestions and engineering review time. Real manufacturing benefit remains an open question.</p></div>
    </section>
    <section className="mt-10 flex flex-wrap items-center justify-between gap-5 rounded-xl border border-brand-teal/30 bg-brand-teal-light p-5 sm:p-7">
      <div>
        <h2 className="font-display text-xl font-medium">Explore this workflow in the live demo</h2>
        <p className="mt-2 text-sm leading-6 text-text-secondary">Try the freeze-drying preview in the guided tour and inspect how evidence reaches human review.</p>
      </div>
      <Link href="/demo/" className="inline-flex items-center gap-2 rounded-control bg-brand-teal px-4 py-3 text-sm font-medium text-white hover:bg-brand-teal-dark">Open the demo <ArrowRight size={16} /></Link>
    </section>
  </article>;
}
