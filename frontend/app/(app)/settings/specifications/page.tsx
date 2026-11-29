'use client';

import { useCallback, useEffect, useState, type FormEvent } from 'react';
import { LoadingSkeleton } from '@/components/shell/WorkspaceStates';
import { displayIdentity } from '@/lib/display-labels';
import { SettingsFrame } from '@/components/shell/SettingsFrame';
import { Button, table } from '@/components/ui';
import { connectorRequest } from '@/lib/connectors-api';
import { processRequest } from '@/lib/process-api';
import type { Member } from '@/lib/organizations-api';
import { useWorkspace } from '@/lib/workspace-context';

type Spec = { spec_id: string; site_id: string; parameter: string; unit: string | null; low: number | null; high: number | null;
  critical_low: number | null; critical_high: number | null; equipment_id: string | null; product_id: string | null;
  trend_rules: boolean; source: string; source_ref: string | null; version: number; approved_by: string; reason?: string };

const BLANK = { parameter: '', unit: '', low: '', high: '', critical_low: '', critical_high: '', equipment_id: '', source_ref: '', reason: '' };
const LIMITS = ['low', 'high', 'critical_low', 'critical_high'] as const;
const num = (v: string) => (v.trim() === '' ? null : Number(v));
const range = (lo: number | null, hi: number | null, unit: string | null) =>
  lo == null && hi == null ? '—' : `${lo ?? '−∞'} – ${hi ?? '∞'}${unit ? ` ${unit}` : ''}`;

/** Approved limits that live data is checked against. Without one, a parameter raises no signals. */
export default function SpecificationsPage() {
  const workspace = useWorkspace();
  const mySites = workspace.organization?.site_ids ?? [];
  const organizationId = workspace.organization?.id;
  const canReadMemberships = workspace.organization?.roles.includes('admin') && !mySites.length;
  const [specs, setSpecs] = useState<Spec[]>([]);
  const [error, setError] = useState('');
  const [busy, setBusy] = useState(false);
  const [site, setSite] = useState('');
  const [siteQuery, setSiteQuery] = useState('');
  const [networkSites, setNetworkSites] = useState<string[]>([]);
  const [loadingSites, setLoadingSites] = useState(true);
  const [siteError, setSiteError] = useState(false);
  const sites = [...new Set([...mySites, ...networkSites, ...specs.map(item => item.site_id)])].filter(id => id && id !== 'unassigned').sort();
  const currentSite = sites.includes(site) ? site : sites.length === 1 ? sites[0] : '';
  const visibleSites = sites.filter(id => id === currentSite || id.toLowerCase().includes(siteQuery.trim().toLowerCase()));
  const [form, setForm] = useState(BLANK);
  const [trend, setTrend] = useState(true);

  const load = useCallback(async () => {
    try { setSpecs((await processRequest<{ specifications: Spec[] }>('/v1/specifications')).specifications); setError(''); }
    catch (e) { setError((e as Error).message); }
  }, []);
  useEffect(() => { void load(); }, [load]);
  useEffect(() => {
    if (!organizationId) return;
    let active = true;
    setLoadingSites(true); setSiteError(false); setNetworkSites([]);
    const sources = [processRequest<{ sites: Record<string, unknown> }>('/v1/network/sites').then(result => Object.keys(result.sites ?? {}))];
    if (canReadMemberships) sources.push(connectorRequest<{ items: Member[] }>('/organization/members')
      .then(result => result.items.flatMap(member => member.site_id ? [member.site_id] : [])));
    void Promise.allSettled(sources).then(results => {
      if (!active) return;
      setNetworkSites(results.flatMap(result => result.status === 'fulfilled' ? result.value : []));
      setSiteError(results.every(result => result.status === 'rejected'));
      setLoadingSites(false);
    });
    return () => { active = false; };
  }, [canReadMemberships, organizationId]);

  const missing = [
    !currentSite && 'Select an existing site.',
    !form.parameter.trim() && 'Enter a parameter.',
    !LIMITS.some(key => form[key] !== '') && 'Enter at least one limit.',
    !form.reason.trim() && 'Give a reason for the limit.',
  ].filter(Boolean);
  const low = num(form.low), high = num(form.high);
  const criticalLow = num(form.critical_low), criticalHigh = num(form.critical_high);
  const invalid =
    (low !== null && high !== null && low >= high && 'Low must be below High.') ||
    (criticalLow !== null && low !== null && criticalLow > low && 'Critical low must be at or below Low.') ||
    (criticalHigh !== null && high !== null && criticalHigh < high && 'Critical high must be at or above High.');
  const canSave = !busy && !missing.length && !invalid;

  async function save(e: FormEvent) {
    e.preventDefault();
    if (!canSave) return;
    setBusy(true); setError('');
    try {
      await processRequest('/v1/specifications', { site_id: currentSite, parameter: form.parameter.trim(), unit: form.unit.trim() || null,
        low, high, critical_low: criticalLow, critical_high: criticalHigh,
        equipment_id: form.equipment_id.trim() || null, source: form.source_ref.trim() ? 'document' : 'manual',
        source_ref: form.source_ref.trim() || null, trend_rules: trend, reason: form.reason.trim() });
      setForm(BLANK); await load();
    } catch (err) { setError((err as Error).message); }
    finally { setBusy(false); }
  }
  const field = (key: keyof typeof BLANK, label: string, opts: { type?: string; placeholder?: string; required?: boolean; wide?: boolean } = {}) =>
    <label className={`flex flex-col gap-1 text-[12px] font-medium text-text-secondary ${opts.wide ? 'sm:col-span-2' : ''}`}><span>{label} {opts.required && <span aria-hidden="true" className="text-brand-teal">*</span>}</span>
      <input value={form[key]} required={opts.required} type={opts.type ?? 'text'} step="any" placeholder={opts.placeholder}
        onChange={e => setForm(f => ({ ...f, [key]: e.target.value }))} className="h-9 rounded border border-border-hairline px-2 text-[13px] font-normal text-text-primary" /></label>;

  return <SettingsFrame title="Specifications" description="Approved limits that live process, lab and delivery data is checked against. Outside a limit raises a deviation signal for review; drifting toward one raises an early warning. Only people who can approve may set limits, and every change is a new version with a reason.">
    {error && <div role="alert" className="workspace-alert">{error}</div>}
    <section className="workspace-panel">
      <form onSubmit={save} className="grid gap-3 p-4 sm:grid-cols-4">
        <div className="space-y-1 sm:col-span-2">
          <label htmlFor="specification-site" className="block text-xs font-medium text-text-secondary">Site <span aria-hidden="true" className="text-brand-teal">*</span></label>
          {loadingSites && !sites.length && <LoadingSkeleton label="Loading available sites" compact />}
          <div className="flex flex-wrap gap-2">
            <input type="search" aria-label="Search existing sites" placeholder="Search existing sites" value={siteQuery}
              onChange={e => setSiteQuery(e.target.value)} disabled={!sites.length}
              className="min-w-28 flex-1 rounded-control border border-border-strong px-2 text-sm" />
            <select id="specification-site" value={currentSite} onChange={e => setSite(e.target.value)}
              aria-describedby="specification-site-help" disabled={!sites.length} required className="min-w-36 flex-1 px-2 text-sm">
              <option value="">{loadingSites && !sites.length ? 'Loading sites…' : !sites.length ? 'No sites available' : !visibleSites.length ? 'No matching sites' : 'Select a site'}</option>
              {visibleSites.map(id => <option key={id} value={id}>{id}</option>)}
            </select>
          </div>
          <p id="specification-site-help" className="text-xs text-text-secondary">{siteError
            ? 'Some sites could not be loaded. You can select from the sites already available to you.'
            : !loadingSites && !sites.length ? 'Your workspace has no sites available for this limit.'
              : sites.length > 0 && !visibleSites.length ? 'Try another site search.' : 'Choose a site you already have access to.'}</p>
        </div>
        {field('parameter', 'Parameter', { required: true, placeholder: 'e.g. DO [%]' })}
        {field('unit', 'Unit', { placeholder: '%' })}
        {field('equipment_id', 'Equipment (optional)', { placeholder: 'all equipment' })}
        <p className="text-xs text-text-secondary sm:col-span-4">Limits <span aria-hidden="true" className="text-brand-teal">*</span> · Enter at least one numeric threshold.</p>
        {field('low', 'Low', { type: 'number' })}
        {field('high', 'High', { type: 'number' })}
        {field('critical_low', 'Critical low', { type: 'number' })}
        {field('critical_high', 'Critical high', { type: 'number' })}
        {field('source_ref', 'Source document', { placeholder: 'e.g. Batch record BR-07 v3', wide: true })}
        {field('reason', 'Reason for this limit', { required: true, wide: true })}
        <label className="flex items-center gap-2 text-[12px] text-text-secondary sm:col-span-3"><input type="checkbox" checked={trend} onChange={e => setTrend(e.target.checked)} />
          Early warning when values drift toward a limit (EWMA / CUSUM / run rules)</label>
        <p id="specification-validation" className="text-xs leading-5 text-text-secondary sm:col-span-3" aria-live="polite">
          {invalid || (missing.length ? missing.join(' ') : 'Ready to save the limit.')}
        </p>
        <div className="flex sm:justify-end"><Button type="submit" variant="primary" aria-describedby="specification-validation" disabled={!canSave}>{busy ? 'Saving…' : 'Save limit'}</Button></div>
      </form>
    </section>
    <section className="workspace-panel mt-4">
      <div className={table.wrap}><table className={table.root}>
        <thead><tr>{['Parameter', 'Site', 'Equipment', 'Limits', 'Critical', 'Early warning', 'Version', 'Approved by'].map(h => <th key={h} className={table.th}>{h}</th>)}</tr></thead>
        <tbody>{specs.length ? specs.map(s => <tr key={s.spec_id} className={table.tr}>
          <td className={table.td}>{s.parameter}{s.source_ref && <span className="block text-[11px] text-text-tertiary">{s.source_ref}</span>}</td>
          <td className={table.td}>{s.site_id}</td><td className={table.td}>{s.equipment_id ?? 'all'}</td>
          <td className={table.td}>{range(s.low, s.high, s.unit)}</td><td className={table.td}>{range(s.critical_low, s.critical_high, s.unit)}</td>
          <td className={table.td}>{s.trend_rules ? 'on' : 'off'}</td><td className={table.td}>v{s.version}</td><td className={table.td}>{displayIdentity(s.approved_by, 'Workspace approver')}</td>
        </tr>) : <tr><td className={table.td} colSpan={8}>No limits yet. Until a parameter has one, its data is stored but never raises a signal.</td></tr>}</tbody>
      </table></div>
    </section>
  </SettingsFrame>;
}
