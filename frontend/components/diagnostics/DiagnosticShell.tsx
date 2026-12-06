'use client';

import { useEffect, useState, type ReactNode } from 'react';
import { LogOut } from 'lucide-react';
import {
  API, authHeaders, redirectToSignIn, selectOrganization, selectedOrganization, signOut, useSession,
} from '@/lib/auth';

type Organization = { id: string; name: string };

export function DiagnosticShell({ children }: { children: ReactNode }) {
  const { user, loading, mode } = useSession();
  const [organizations, setOrganizations] = useState<Organization[]>([]);
  const [account, setAccount] = useState<{ userId: string; organizationId: string } | null>(null);
  const [error, setError] = useState('');
  const [retried, setRetried] = useState(0);

  useEffect(() => {
    if (!loading && !user) redirectToSignIn('required');
  }, [loading, user]);

  const userId = user?.id;
  useEffect(() => {
    if (!userId) return;
    let active = true;
    void authHeaders().then(headers => fetch(`${API}/v1/account`, { headers, cache: 'no-store' }))
      .then(async response => {
        if (!active) return;
        if (response.status === 401) { redirectToSignIn(); return; }
        if (!response.ok) throw new Error('Could not load your organizations.');
        const data: { organizations: Organization[] } = await response.json();
        if (!active) return;
        const prior = selectedOrganization(userId);
        const choice = data.organizations.find(organization => organization.id === prior) ?? data.organizations[0];
        const organizationId = choice?.id ?? '';
        if (mode === 'supabase') selectOrganization(userId, organizationId);
        setOrganizations(data.organizations);
        setAccount({ userId, organizationId });
      }).catch(failure => {
        if (active) setError(failure instanceof Error ? failure.message : 'Could not load your organizations.');
      });
    return () => { active = false; };
  }, [userId, mode, retried]);

  async function leave() {
    try { await signOut(); window.location.assign('/sign-in/'); }
    catch (failure) { setError(failure instanceof Error ? failure.message : 'Sign-out failed.'); }
  }

  const ready = account && account.userId === userId;
  return <div className="workspace-app">
    <a className="skip-workspace" href="#workspace-main">Skip to diagnostics</a>
    <header className="workspace-header">
      <a href="/diagnostics/" className="brand-mark">
        <img src="/brand/favicon-transparent.svg" alt="" width="24" height="32" />
        <span>Sievance</span>
      </a>
      {user && <div className="workspace-account">
        {ready && mode === 'supabase' && organizations.length > 1
          ? <label className="organization-choice"><span>Organization</span>
            <select value={account.organizationId} onChange={event => {
              const organizationId = event.target.value;
              selectOrganization(user.id, organizationId);
              setAccount({ userId: user.id, organizationId });
            }}>
              {organizations.map(org => <option key={org.id} value={org.id}>{org.name}</option>)}
            </select>
          </label>
          : ready && organizations[0] && <span className="organization-name">{organizations[0].name}</span>}
        <button className="chrome-button" type="button" onClick={leave}><LogOut size={15} aria-hidden /> Sign out</button>
      </div>}
    </header>
    <main className="workspace-main" id="workspace-main">
      {error && <div className="workspace-message"><p role="alert">{error}</p>
        {!ready && <button className="chrome-button" type="button" onClick={() => { setError(''); setRetried(value => value + 1); }}>Retry</button>}
      </div>}
      {ready ? <div key={`${userId}/${account.organizationId}`}>{children}</div>
        : !error && <p role="status" className="workspace-message">Opening your diagnostic workspace…</p>}
    </main>
  </div>;
}
