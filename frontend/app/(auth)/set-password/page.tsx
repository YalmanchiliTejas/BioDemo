'use client';

import { useState, type FormEvent } from 'react';
import { LANDING, updatePassword } from '@/lib/auth';

export default function SetPasswordPage() {
  const [password, setPassword] = useState('');
  const [error, setError] = useState('');
  const [busy, setBusy] = useState(false);
  async function save(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    setBusy(true); setError('');
    try { await updatePassword(password); window.location.assign(LANDING); }
    catch (failure) { setError(failure instanceof Error ? failure.message : 'Password reset failed.'); setBusy(false); }
  }
  return <main className="auth-page"><section className="auth-box">
    <h1>Set a new password</h1>
    <form className="auth-form" onSubmit={save}>
      <label>New password<input type="password" autoComplete="new-password" value={password} onChange={event => setPassword(event.target.value)} required minLength={8} /></label>
      <button type="submit" className="chrome-button primary" disabled={busy}>Save password</button>
    </form>
    {error && <p role="alert" className="auth-error">{error}</p>}
    <a className="text-action" href="/sign-in/">Back to sign-in</a>
  </section></main>;
}
