'use client';

import { useEffect, useState, type FormEvent } from 'react';
import { ArrowRight } from 'lucide-react';
import { authMode, LANDING, localAccounts, sendPasswordReset, signIn, signInAvailable } from '@/lib/auth';

export default function SignInPage() {
  const [email, setEmail] = useState('');
  const [password, setPassword] = useState('');
  const [local, setLocal] = useState<Awaited<ReturnType<typeof localAccounts>>>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  const [message, setMessage] = useState('');

  useEffect(() => {
    if (new URLSearchParams(window.location.search).get('reason') === 'expired') {
      setMessage('Sign in again to continue.');
    }
    if (authMode() === 'development') void localAccounts().then(setLocal);
  }, []);

  async function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    setError(''); setMessage(''); setBusy(true);
    try {
      await signIn(email, password);
      window.location.assign(LANDING);
    } catch (failure) {
      setError(failure instanceof Error ? failure.message : 'Sign-in failed.');
      setBusy(false);
    }
  }

  async function reset() {
    if (!email) { setError('Enter your work email to request a reset.'); return; }
    setError(''); setMessage(''); setBusy(true);
    try { await sendPasswordReset(email); setMessage('Check your email for the reset link.'); }
    catch (failure) { setError(failure instanceof Error ? failure.message : 'Password reset failed.'); }
    finally { setBusy(false); }
  }

  return <main className="auth-page"><section className="auth-box">
    <a href="/diagnostics/" className="brand-mark"><img src="/brand/favicon-transparent.svg" alt="" width="24" height="32" /><span>Sievance</span></a>
    <h1>Sign in to Diagnostics</h1>
    {!signInAvailable() ? <p>Ask your administrator to configure organization sign-in.</p> :
      <form className="auth-form" onSubmit={submit}>
        <label>Work email<input type="email" autoComplete="username" value={email} onChange={event => setEmail(event.target.value)} required /></label>
        <label>Password<input type="password" autoComplete="current-password" value={password} onChange={event => setPassword(event.target.value)} required /></label>
        <button type="submit" className="chrome-button primary" disabled={busy}>Sign in <ArrowRight size={15} aria-hidden /></button>
        {authMode() === 'supabase' && <button type="button" className="text-action" onClick={reset} disabled={busy}>Reset password</button>}
      </form>}
    {local && <details className="local-accounts"><summary>Local test accounts</summary>
      {local.default_password && <p>Password <code>sievance-local</code></p>}
      {local.accounts.map(account => <button type="button" className="text-action" key={account.email} onClick={() => setEmail(account.email)}>{account.email}</button>)}
    </details>}
    {message && <p role="status">{message}</p>}
    {error && <p role="alert" className="auth-error">{error}</p>}
  </section></main>;
}
