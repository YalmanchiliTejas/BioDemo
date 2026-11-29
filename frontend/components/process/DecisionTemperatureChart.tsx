'use client';

import { useState } from 'react';
import { cn } from '@/lib/cn';
import data from '@/data/lyo-study.json';
import exampleCase from '@/public/case-study-results/freeze-drying/illustrative-case.json';
import { format, TemperatureChart, type TemperaturePoint } from './LyoCharts';

const schedules = [
  { id: 'keep', label: 'KEEP' },
  { id: 'cool', label: '−30°C' },
  { id: 'moderate', label: '−26°C' },
  { id: 'warm', label: '−22°C' },
] as const;

type Schedule = typeof schedules[number]['id'];

// TODO(study): Add the precomputed cool (−30°C) and moderate (−26°C) forecast
// arrays to the source illustrative-trajectories.json and rerun export_lyo_study.py.
// Each series uses [{time_h, temperature_c}], with null meaning no population is still drying.
const trajectories: Partial<Record<Schedule, TemperaturePoint[]>> = data.example.series;
const availableSchedules = schedules.flatMap(schedule => {
  const points = trajectories[schedule.id];
  return points?.length ? [{ ...schedule, points }] : [];
});
const missingSchedules = schedules.filter(schedule => !trajectories[schedule.id]?.length);
const lastHour = Math.ceil(Math.max(...availableSchedules.flatMap(schedule => [
  schedule.points.at(-1)?.time_h ?? 0,
  exampleCase.reference_summaries[schedule.id].completion_time_h,
])) / 6) * 6;

export function DecisionTemperatureChart() {
  const [selected, setSelected] = useState<Schedule>('keep');
  const schedule = availableSchedules.find(option => option.id === selected) ?? availableSchedules[0];
  const { completion_time_h, first_critical_h } = exampleCase.reference_summaries[schedule.id];
  const criticalTemperature = data.example.critical_temperature_c;
  const peak = Math.max(...schedule.points.flatMap(point => point.temperature_c === null ? [] : [point.temperature_c]));
  const margin = criticalTemperature - peak;
  const color = margin < 0 ? '#b45309' : '#0e7490';

  return <>
    <div role="group" aria-label="Shelf schedule" className="flex flex-wrap gap-2">
      {availableSchedules.map(({ id, label }) => <button
        key={id}
        type="button"
        aria-pressed={schedule.id === id}
        onClick={() => setSelected(id)}
        className={cn('min-h-10 rounded-control border px-4 py-2 text-xs font-medium', schedule.id === id
          ? 'border-brand-teal bg-brand-teal-light text-brand-teal-dark'
          : 'border-border-strong text-text-secondary hover:border-brand-teal')}
      >{label}</button>)}
    </div>
    <div className="mt-4 grid gap-5 lg:grid-cols-[minmax(0,1fr)_13rem]">
      <div className="min-w-0">
        <TemperatureChart label={schedule.label} points={schedule.points} color={color} lastHour={lastHour}
          criticalTemperature={criticalTemperature} observationCutoff={data.example.observations_until_h} />
        <p className="mt-2 text-xs leading-5 text-text-secondary">Shaded area shows available observations through hour 6. Alternative shelf schedules start at hour 6.</p>
      </div>
      <div role="status" aria-atomic="true" className="self-start rounded-control border border-border-hairline bg-canvas p-4">
        <p className="text-xs font-semibold text-text-primary">{schedule.id === 'keep' ? 'KEEP · planned schedule' : `Shelf ${schedule.label} from hour 6`}</p>
        <dl className="mt-3 space-y-3 text-xs text-text-secondary">
          <div><dt>Drying completion</dt><dd className="mt-1 text-base font-semibold tabular-nums text-text-primary">{format(completion_time_h)} h</dd></div>
          <div><dt>Sampled ΔT<sub>margin</sub> to −28°C</dt><dd className={cn('mt-1 text-base font-semibold tabular-nums', margin < 0 ? 'text-amber-800' : 'text-brand-teal')}>{margin < 0 ? '−' : '+'}{format(Math.abs(margin), 3)}°C</dd></div>
        </dl>
        <p className="mt-3 border-t border-border-hairline pt-3 text-xs leading-5 text-text-secondary">
          {first_critical_h === null ? 'Stayed below the limit at sampled times.' : `First sampled crossing at ${format(first_critical_h)} h.`}
        </p>
      </div>
    </div>
    <a href="/case-study-results/freeze-drying/illustrative-trajectories.json" download className="mt-3 inline-block text-xs font-semibold text-brand-teal hover:underline">Download the plotted trajectories · JSON</a>
    {missingSchedules.length > 0 && <details className="mt-3 text-xs leading-5 text-text-secondary">
      <summary className="cursor-pointer font-medium text-brand-teal">Other permitted schedules</summary>
      <p className="mt-2">The archive includes completion times for the following schedules. Sampled temperatures are unavailable.</p>
      <ul className="mt-1 list-disc pl-4">
        {missingSchedules.map(({ id, label }) => <li key={id}>{label} · {exampleCase.reference_summaries[id].completion_time_h.toFixed(2)} h</li>)}
      </ul>
    </details>}
  </>;
}
