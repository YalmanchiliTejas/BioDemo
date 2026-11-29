'use client';

import type { ReactNode } from 'react';
import data from '@/data/lyo-study.json';

export const agentArms = [
  {key:'A', label:'Agent', color:'#64748b'},
  {key:'C', label:'Agent + revised model', color:'#0e7490'},
] as const;
export type Cohort = 'primary' | 'sensitivity';
export type Task = 'forecast' | 'pretransfer';
export const format = (value:number, digits=2) => value.toLocaleString('en-US',{maximumFractionDigits:digits});
export const eyebrow = 'text-[11px] font-semibold uppercase tracking-[.14em] text-text-tertiary';

export function Figure({title,description,note,children}:{title:string;description?:string;note:ReactNode;children:ReactNode}) {
  return <figure className="min-w-0 rounded-xl border border-border-hairline bg-surface p-5 sm:p-7">
    <h3 className="text-base font-semibold tracking-tight">{title}</h3>
    {description && <p className="mt-2 text-xs leading-5 text-text-secondary">{description}</p>}
    <div className="my-7">{children}</div>
    <figcaption className="border-t border-border-hairline pt-4 text-xs leading-5 text-text-secondary">{note}</figcaption>
  </figure>;
}

export function Bars({rows,max,unit}:{rows:{label:string;value:number;color:string;detail?:string}[];max:number;unit:string}) {
  return <div role="img" aria-label={rows.map(r=>`${r.label}: ${r.detail??`${format(r.value)} ${unit}`}`).join('; ')+'. Axis starts at zero.'}>
    <div className="space-y-6">{rows.map(row=><div key={row.label}>
      <div className="mb-2 flex flex-wrap justify-between gap-2 text-xs"><span className="text-text-secondary">{row.label}</span><strong className="tabular-nums">{row.detail??`${format(row.value)} ${unit}`}</strong></div>
      <div className="h-7 overflow-hidden rounded-sm bg-surface-secondary"><div className="h-full rounded-r-sm" style={{width:`${row.value/max*100}%`,background:row.color}}/></div>
    </div>)}</div><div className="mt-3 flex justify-between text-[10px] text-text-tertiary"><span>0</span><span>{format(max)} {unit}</span></div>
  </div>;
}

const outcomes = [
  {key:'feasible_selections',label:'Feasible',color:'#0e7490'},
  {key:'unsafe_selections',label:'Unsafe',color:'#b45309'},
  {key:'characterize',label:'Characterize',color:'#a78bfa'},
  {key:'failed',label:'No valid submission',color:'#cbd5e1'},
] as const;

export function OutcomeChart({cohort}:{cohort:Cohort}) {
  const groups=data.cohorts[cohort].groups;
  return <div>
    <div className="space-y-6">{agentArms.map(arm=>{
      const group=groups[arm.key].all;
      return <div key={arm.key} role="img" aria-label={`${arm.label}: ${outcomes.map(o=>`${group[o.key]} ${o.label}`).join(', ')}; ${group.planned} sessions.`}>
        <div className="mb-3 flex flex-wrap justify-between gap-2 text-xs"><span className="font-medium">{arm.label}</span><strong className="tabular-nums text-brand-teal">{group.feasible_selections}/{group.planned} feasible</strong></div>
        <div className="grid grid-cols-12 gap-1.5" aria-hidden="true">{outcomes.flatMap(o=>Array.from({length:group[o.key]},(_,i)=><span key={`${o.key}-${i}`} title={o.label} className="aspect-square rounded-sm" style={{background:o.color}}/>))}</div>
      </div>;
    })}</div>
    <div className="mt-5 flex flex-wrap gap-x-4 gap-y-2 text-[10px] text-text-secondary">{outcomes.map(o=><span key={o.key}><i className="mr-1.5 inline-block h-2.5 w-2.5 rounded-sm" style={{background:o.color}}/>{o.label}</span>)}</div>
    <details className="mt-4 text-xs"><summary className="cursor-pointer text-brand-teal underline underline-offset-4">Read the outcome counts</summary><div className="mt-3 overflow-x-auto"><table className="w-full text-left text-[11px]"><caption className="sr-only">All session outcomes, including failures</caption><thead><tr><th scope="col" className="py-2 pr-3">Outcome</th>{agentArms.map(a=><th scope="col" className="py-2 pr-3" key={a.key}>{a.label}</th>)}</tr></thead><tbody>{outcomes.map(o=><tr key={o.key} className="border-t border-border-hairline"><th scope="row" className="py-2 pr-3 font-normal">{o.label}</th>{agentArms.map(a=><td className="py-2" key={a.key}>{groups[a.key].all[o.key]}</td>)}</tr>)}</tbody></table></div></details>
  </div>;
}

export function BudgetChart() {
  const y=(value:number)=>170-value/12*140;
  return <svg viewBox="0 0 480 240" className="w-full" role="img" aria-label="Same six cases and two tasks: agent submissions rose from 3 of 12 to 8 of 12; agent plus revised model remained 12 of 12. Budget and submission policy changed together.">
    {[0,4,8,12].map(n=><g key={n}><path d={`M65 ${y(n)}H405`} stroke="#e2e8f0"/><text x="48" y={y(n)+4} textAnchor="end" fontSize="11" fill="#64748b">{n}</text></g>)}
    {agentArms.map(arm=>{const b=data.budget[arm.key];return <g key={arm.key}><path d={`M100 ${y(b.primary)}L365 ${y(b.sensitivity)}`} stroke={arm.color} strokeWidth="3"/><circle cx="100" cy={y(b.primary)} r="5" fill={arm.color}/><circle cx="365" cy={y(b.sensitivity)} r="5" fill={arm.color}/><text x="87" y={y(b.primary)-11} textAnchor="end" fill={arm.color} fontSize="12" fontWeight="600">{b.primary}/12</text><text x="378" y={y(b.sensitivity)-11} fill={arm.color} fontSize="12" fontWeight="600">{b.sensitivity}/12</text></g>;})}
    <text x="100" y="197" textAnchor="middle" fontSize="11" fill="#475569">Original protocol</text><text x="100" y="214" textAnchor="middle" fontSize="10" fill="#64748b">4 calls · 120 seconds</text>
    <text x="365" y="197" textAnchor="middle" fontSize="11" fill="#475569">Follow-up protocol</text><text x="365" y="214" textAnchor="middle" fontSize="10" fill="#64748b">8 calls · 240 seconds</text>
  </svg>;
}

export type TemperaturePoint = { time_h: number; temperature_c: number | null };

export function TemperatureChart({ label, points, color, lastHour, criticalTemperature, observationCutoff }: {
  label: string;
  points: TemperaturePoint[];
  color: string;
  lastHour: number;
  criticalTemperature: number;
  observationCutoff: number;
}) {
  const x = (hour: number) => 32 + hour / lastHour * 352;
  const y = (temperature: number) => 155 - (temperature + 46) / 20 * 119;
  let penDown = false;
  const trajectory = points.map(point => {
    if (point.temperature_c === null) {
      penDown = false;
      return '';
    }
    const command = penDown ? 'L' : 'M';
    penDown = true;
    return `${command}${x(point.time_h).toFixed(2)},${y(point.temperature_c).toFixed(2)}`;
  }).join(' ');
  const ticks = Array.from({ length: 4 }, (_, index) => Math.round(lastHour * index / 3));
  return <svg viewBox="0 0 400 194" className="w-full" role="img" aria-label={`Hottest still-drying population on the ${label} schedule. Synthetic reference outcome with a ${criticalTemperature}°C critical limit.`}>
    <rect x={x(0)} y="36" width={x(observationCutoff) - x(0)} height="119" fill="#f1f5f9" />
    <text x="32" y="14" fontSize="11" fill="#475569">Hottest still-drying population (°C)</text>
    {[-45, -40, -35, -30].map(temperature => <g key={temperature}>
      <path d={`M32 ${y(temperature)}H384`} stroke="#e2e8f0" />
      <text x="25" y={y(temperature) + 4} textAnchor="end" fontSize="11" fill="#475569">{temperature}</text>
    </g>)}
    {ticks.map(hour => <text key={hour} x={x(hour)} y="172" textAnchor="middle" fontSize="11" fill="#475569">{hour}</text>)}
    <path d={`M32 ${y(criticalTemperature)}H384`} stroke="#b45309" strokeDasharray="5 4" />
    <text x="384" y={y(criticalTemperature) - 7} textAnchor="end" fill="#92400e" fontSize="11">−{Math.abs(criticalTemperature)}°C critical limit</text>
    <path d={`M${x(observationCutoff)} 36V155`} stroke="#94a3b8" strokeDasharray="3 3" />
    <path d={trajectory} fill="none" stroke={color} strokeWidth="2.5" />
    <text x="208" y="191" textAnchor="middle" fontSize="11" fill="#475569">Elapsed time (hours)</text>
  </svg>;
}
