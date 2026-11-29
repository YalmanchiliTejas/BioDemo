'use client';

import Link from 'next/link';
import type { ReactNode } from 'react';
import { LANDING, useSession } from '@/lib/auth';
import { CONTACT_URL, PRIVACY_URL, PUBLIC_NAV, TERMS_URL } from './public-site-links';

export function PublicSiteFooter({ children }: { children?: ReactNode }) {
  const { user, loading } = useSession();
  return <footer className="lp-footer border-t border-white/10 bg-ink text-white" data-testid="public-site-footer">
    <div className="mx-auto max-w-6xl px-6 py-12 min-[1200px]:px-0">
      <div className="flex flex-wrap items-start justify-between gap-8">
        <div>
          <p className="font-display text-4xl font-light tracking-tight">Sievance</p>
          <p className="mt-2 text-sm leading-6 text-white/75">Pharmaceutical manufacturing intelligence, with evidence in view.</p>
        </div>
        <nav aria-label="Footer" className="grid grid-cols-2 gap-x-7 gap-y-2 text-sm text-white/80 sm:gap-x-12">
          {PUBLIC_NAV.map(({ href, label }) => <Link key={href} href={href} className="hover:text-white hover:underline">{label}</Link>)}
          <Link href={user ? LANDING : '/sign-in/'} className={loading ? 'invisible' : 'hover:text-white hover:underline'}>{user ? 'Go to app' : 'Sign in'}</Link>
          <Link href={PRIVACY_URL || '/company/#privacy'} className="hover:text-white hover:underline">Privacy</Link>
          <Link href={TERMS_URL || '/company/#terms'} className="hover:text-white hover:underline">Terms</Link>
          <Link href={CONTACT_URL || '/company/#contact'} className="hover:text-white hover:underline">Contact</Link>
        </nav>
      </div>
      {children && <div className="mt-8 space-y-2 border-t border-white/15 pt-5 text-xs leading-6 text-white/75">{children}</div>}
    </div>
  </footer>;
}
