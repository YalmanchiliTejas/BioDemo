import { useEffect, useState, type FormEvent } from 'react';
import { createRoot } from 'react-dom/client';
import { ScanLine } from 'lucide-react';
import { ExtractionWorkspace } from './ExtractionWorkspace';
import './workspace.css';
import './extraction.css';

type Account = { email: string; label: string };
const errorText = (error: unknown) => error instanceof Error ? error.message : 'Could not reach the local workspace.';

function SignIn({ onSignIn }: { onSignIn: (account: Account) => void }) {
  const [error, setError] = useState('');
  const [busy, setBusy] = useState(false);
  async function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const input = new FormData(event.currentTarget);
    setBusy(true);
    setError('');
    try {
      const response = await fetch('/v1/session', {
        method: 'POST', headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ email: input.get('email'), password: input.get('password') }),
      });
      if (!response.ok) throw new Error(response.status === 401 ? 'Email or password is incorrect.' : 'Could not sign in.');
      onSignIn(await response.json() as Account);
    } catch (err) { setError(errorText(err)); }
    finally { setBusy(false); }
  }

  return <section className="dx-workspace dx-panel sign-in">
    <h1>Sign in to document ingestion</h1>
    <p>Use your local reviewer or operator account.</p>
    <form onSubmit={submit}>
      <label className="dx-label">Email<input name="email" type="email" autoComplete="username" maxLength={128} required /></label>
      <label className="dx-label">Password<input name="password" type="password" autoComplete="current-password" maxLength={512} required /></label>
      {error ? <p className="dx-inline-error" role="alert">{error}</p> : null}
      <button className="dx-button dx-primary" disabled={busy}>{busy ? 'Signing in…' : 'Sign in'}</button>
    </form>
  </section>;
}

function App() {
  const [account, setAccount] = useState<Account | null | undefined>();
  const [error, setError] = useState('');

  useEffect(() => {
    const controller = new AbortController();
    fetch('/v1/session', { signal: controller.signal, cache: 'no-store' })
      .then(async response => {
        if (response.status === 401) setAccount(null);
        else if (response.ok) setAccount(await response.json() as Account);
        else throw new Error('Could not check workspace access.');
      })
      .catch(err => { if (!controller.signal.aborted) setError(errorText(err)); });
    return () => controller.abort();
  }, []);

  async function signOut() {
    setError('');
    try {
      const response = await fetch('/v1/session/end', { method: 'POST' });
      if (!response.ok) throw new Error('Could not sign out.');
      setAccount(null);
    } catch (err) { setError(errorText(err)); }
  }

  return <>
    <header className="app-bar">
      <a href="/document-extraction/" className="brand"><ScanLine size={21} aria-hidden="true" />Sievance</a>
      {account ? <div className="account"><span>{account.label}</span><button onClick={() => void signOut()}>Sign out</button></div> : null}
    </header>
    <main>
      {error ? <p className="app-error" role="alert">{error}</p> : null}
      {account ? <ExtractionWorkspace /> : account === null ? <SignIn onSignIn={setAccount} />
        : !error ? <p className="app-loading" role="status">Checking workspace access…</p> : null}
    </main>
  </>;
}

createRoot(document.getElementById('root')!).render(<App />);
