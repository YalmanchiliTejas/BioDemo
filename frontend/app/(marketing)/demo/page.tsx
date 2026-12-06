'use client';

import { useRef, useState } from 'react';
import { ArrowDown, ArrowRight, ClipboardCheck, FlaskConical, Gauge, Loader2, Workflow } from 'lucide-react';
import { PublicSiteHeader } from '@/components/shell/PublicSiteHeader';
import { PublicSiteFooter } from '@/components/shell/PublicSiteFooter';
import { Turnstile, TURNSTILE_SITE_KEY, type TurnstileHandle } from '@/components/demo/Turnstile';
import { adoptLocalDemoTenant, DemoSignedInError, LANDING, selectOrganization, signInAvailable, signInForDemo, signOut } from '@/lib/auth';
import { CONTACT_URL, startDemo, type Persona } from '@/lib/demo-api';
import { ProcessApiError } from '@/lib/process-api';
import { PlatformTour } from '@/components/demo/PlatformTour';

const PERSONAS: { id: Persona; title: string; value: string; icon: typeof Gauge }[] = [
  { id: 'process_engineer', title: 'Process Engineer', value: 'Run pharmaceutical models, inspect predictions, or investigate a batch.', icon: FlaskConical },
  { id: 'msat', title: 'MSAT', value: 'Review CDMO data against its sources and see what a transfer still needs.', icon: Workflow },
  { id: 'qa', title: 'Quality (QA)', value: 'Triage an overnight deviation, find precedents, prepare the review.', icon: ClipboardCheck },
  { id: 'executive', title: 'Executive', value: 'See what needs attention this week, and who owns it.', icon: Gauge },
];
const SANDBOX_PATH = '/cmo/';
type DemoLaunch = { role: Persona; target: string };
const SANDBOX: DemoLaunch = { role: 'msat', target: SANDBOX_PATH };
const DEMO_NOTICE = 'This demo starts with synthetic data. You may upload non-confidential files you are authorized to share in Deliveries. Uploaded files are stored for processing. We keep demo conversations and feedback for up to 90 days to improve the product. Don’t enter confidential information.';

/** One click into a private demo workspace with sample data and scenarios for the chosen role. */
export default function DemoStartPage() {
  const [persona, setPersona] = useState<Persona | null>(null);
  const [accepted, setAccepted] = useState(false);
  const [busy, setBusy] = useState(false);
  const [launch, setLaunch] = useState<DemoLaunch>(SANDBOX);
  const [error, setError] = useState('');
  const [capacity, setCapacity] = useState(false);
  const [signedIn, setSignedIn] = useState(false);
  const [captcha, setCaptcha] = useState('');
  const turnstile = useRef<TurnstileHandle>(null);
  const needsCaptcha = Boolean(TURNSTILE_SITE_KEY) && !captcha;

  async function start(nextLaunch: DemoLaunch) {
    if (busy || needsCaptcha || !signInAvailable()) return;
    setLaunch(nextLaunch);
    setBusy(true); setError(''); setCapacity(false); setSignedIn(false);
    try {
      await signInForDemo(captcha || undefined);
      const workspace = await startDemo(nextLaunch.role);
      const tenant = workspace.tenant_id ?? workspace.organization_id;
      if (tenant) adoptLocalDemoTenant(tenant);
      await selectOrganization(workspace.organization_id ?? tenant ?? '');
      window.location.assign(nextLaunch.target);
    } catch (e) {
      if (e instanceof ProcessApiError && (e.status === 429 || e.status === 503)) setCapacity(true);
      if (e instanceof DemoSignedInError) setSignedIn(true);
      setError((e as Error).message || 'The demo could not start. Try again in a moment.');
      turnstile.current?.reset(); // tokens are single-use
      setBusy(false);
    }
  }

  return <>
    <PublicSiteHeader />
    <main className="min-h-[60vh] bg-canvas px-5 py-6 sm:px-10">
    <div className="mx-auto max-w-6xl pb-12 pt-10">
      <h1 className="text-3xl font-medium tracking-tight sm:text-5xl">Try Sievance</h1>
      <div className="mt-6 grid gap-4 md:grid-cols-2">
        <section className="rounded-xl border border-brand-teal/30 bg-surface p-5 sm:p-7" aria-labelledby="sandbox-heading">
          <p className="lp-eyebrow">Working Now · CDMO Deliveries</p>
          <h2 id="sandbox-heading" className="mt-2 font-display text-2xl font-medium">Interactive CDMO Sandbox</h2>
          <p className="mt-3 text-sm leading-6 text-text-secondary">Open the live CHO delivery workspace as a guest. Start with sample files, review real source-linked values and ask the assistant about a verified delivery.</p>
          <p id="sandbox-notice" className="mt-4 text-xs leading-5 text-text-secondary">{DEMO_NOTICE} Workspace access expires after 24 hours.</p>
          {TURNSTILE_SITE_KEY && <div className="mt-4" id="sandbox-verification">
            <p role="status" className="text-xs leading-5 text-text-secondary">{needsCaptcha
              ? 'Complete the verification below to enable the sandbox.'
              : 'Verification complete. You can open the sandbox.'}</p>
            <Turnstile ref={turnstile} onToken={setCaptcha} onError={setError} />
          </div>}
          <button type="button" aria-describedby={TURNSTILE_SITE_KEY ? 'sandbox-notice sandbox-verification' : 'sandbox-notice'} className="lp-btn lp-btn-primary mt-5 px-4 disabled:cursor-not-allowed disabled:border disabled:border-border-strong disabled:bg-surface-secondary disabled:text-text-secondary"
            disabled={busy || needsCaptcha || !signInAvailable()} onClick={() => void start(SANDBOX)}>
            {busy && launch.target === SANDBOX_PATH
              ? <><Loader2 className="h-4 w-4 animate-spin" />Preparing workspace…</>
              : <>Accept &amp; open sandbox <ArrowRight className="h-4 w-4" /></>}
          </button>
        </section>
        <section className="rounded-xl border border-border-hairline bg-surface p-5 sm:p-7" aria-labelledby="tour-launch-heading">
          <h2 id="tour-launch-heading" className="font-display text-2xl font-medium">2-Minute Platform Tour</h2>
          <p className="mt-3 text-sm leading-6 text-text-secondary">Explore the five-step synthetic UP-01 walkthrough, from data intake through human review. Jump to the step that matters to you.</p>
          <a href="#platform-tour" className="lp-btn lp-btn-outline mt-5">Start guided tour <ArrowDown className="h-4 w-4" /></a>
        </section>
      </div>
      {error && <div role="alert" className="mt-5 max-w-3xl rounded-lg bg-status-critical-bg px-4 py-3 text-sm text-text-primary">{error}
        {capacity && CONTACT_URL && <> <a href={CONTACT_URL} className="font-medium text-brand-teal underline">Talk to us</a> and we’ll set one up for you.</>}
        {signedIn && <div className="mt-2"><button type="button" disabled={busy} onClick={async () => { await signOut().catch(() => undefined); await start(launch); }}
          className="font-medium text-brand-teal underline">Sign out and start the demo</button> <span className="text-text-secondary">or open this page in a private window.</span></div>}</div>}
      {!signInAvailable() && <p className="mt-5 text-sm text-text-secondary">Demo workspaces aren’t available on this deployment.</p>}

      <details className="mt-5 rounded-xl border border-border-hairline bg-surface px-5 py-4">
        <summary className="cursor-pointer text-sm font-medium text-brand-teal">Explore an assistant workspace by role</summary>
        <p className="mt-4 max-w-3xl text-sm leading-6 text-text-secondary">Pick your role. You get a private workspace with sample batch, lab and deviation data and realistic scenarios to try with the assistant. Explore the model library with ready-to-run synthetic configurations.</p>
        <fieldset className="mt-10">
          <legend className="mb-3 text-sm font-medium text-text-secondary">Your role</legend>
          <div className="grid gap-3 sm:grid-cols-2">{PERSONAS.map(p => <label key={p.id}
            className={`flex cursor-pointer gap-3 rounded-xl border bg-white p-5 transition-colors ${persona === p.id ? 'border-brand-teal ring-2 ring-brand-teal/20' : 'border-border-hairline hover:border-brand-teal/60'}`}>
            <input type="radio" name="persona" value={p.id} checked={persona === p.id} onChange={() => setPersona(p.id)} className="sr-only" />
            <p.icon className="mt-0.5 h-5 w-5 shrink-0 text-brand-teal" />
            <span><span className="block text-[15px] font-medium text-ink">{p.title}</span><span className="mt-1 block text-sm leading-6 text-text-secondary">{p.value}</span></span>
          </label>)}</div>
        </fieldset>

        <label className="mt-8 flex max-w-3xl items-start gap-3 rounded-lg border border-border-hairline bg-white p-4 text-sm leading-6">
          <input type="checkbox" checked={accepted} onChange={e => setAccepted(e.target.checked)} className="mt-1 h-4 w-4 shrink-0" />
          <span>{DEMO_NOTICE} <span className="text-text-tertiary">Workspace access expires after 24 hours.</span></span>
        </label>

        <div className="mt-6 flex flex-wrap items-center gap-4">
          <button type="button" onClick={() => { if (persona && accepted) void start({ role: persona, target: LANDING }); }} disabled={!persona || !accepted || busy || needsCaptcha || !signInAvailable()} className="lp-btn lp-btn-primary px-4 disabled:opacity-40">
            {busy && launch.target === LANDING ? <><Loader2 className="h-4 w-4 animate-spin" />Preparing your workspace…</> : <>Start the demo<ArrowRight className="h-4 w-4" /></>}</button>
        </div>
        {!busy && (!persona || !accepted || needsCaptcha) && <p className="mt-3 text-[13px] text-text-tertiary">{!persona ? 'Choose your role above to start.' : !accepted ? 'Tick the box above to start.' : 'Checking you’re not a bot…'}</p>}
        {CONTACT_URL && <p className="mt-8 text-sm text-text-secondary">Rather talk it through, or want to try it on your own data? <a href={CONTACT_URL} className="font-medium text-brand-teal underline">Talk to us</a>.</p>}
      </details>
      <div className="mt-12 border-t border-border-hairline pt-10"><PlatformTour /></div>
    </div>
    </main>
    <PublicSiteFooter />
  </>;
}
