'use client';

import { useEffect, useRef, useState } from 'react';
import Link from 'next/link';
import { usePathname } from 'next/navigation';
import { Menu, X } from 'lucide-react';
import { LANDING, useSession } from '@/lib/auth';
import { BrandMark } from './BrandMark';
import { PUBLIC_NAV } from './public-site-links';

export function PublicSiteHeader() {
  const { user, loading } = useSession();
  const pathname = usePathname();
  const [open, setOpen] = useState(false);
  const toggle = useRef<HTMLButtonElement>(null);
  useEffect(() => setOpen(false), [pathname]);
  useEffect(() => {
    if (!open) return;
    const close = (event: KeyboardEvent) => {
      if (event.key !== 'Escape') return;
      setOpen(false);
      toggle.current?.focus();
    };
    document.addEventListener('keydown', close);
    return () => document.removeEventListener('keydown', close);
  }, [open]);
  const links = PUBLIC_NAV.map(({ href, label }) => {
    const active = href === '/demo/' || href === '/case-studies/' ? pathname.startsWith(href) : false;
    return <Link key={href} href={href} aria-current={active ? 'page' : undefined} onClick={() => setOpen(false)}
      className={`block rounded-control px-3 py-2 text-sm font-medium hover:bg-surface-secondary hover:text-brand-teal-dark ${active ? 'bg-brand-teal-light text-brand-teal-dark' : 'text-text-secondary'}`}>
      {label}
    </Link>;
  });
  return <header className="sticky top-0 z-50 border-b border-border-hairline bg-surface" data-testid="public-site-header">
    <div className="mx-auto flex h-16 max-w-6xl items-center justify-between gap-2 px-4 min-[1200px]:px-0 sm:px-6">
      <BrandMark href="/" />
      <nav className="hidden items-center gap-1 lg:flex" aria-label="Public navigation">{links}</nav>
      <div className="flex shrink-0 items-center gap-2">
        {loading ? <span className="h-9 w-[74px] rounded-control bg-surface-secondary" role="status" aria-label="Checking sign-in" />
          : <Link href={user ? LANDING : '/sign-in/'} className="whitespace-nowrap rounded-control bg-brand-teal px-3 py-2 text-sm font-medium text-white hover:bg-brand-teal-dark">{user ? 'Go to app' : 'Sign in'}</Link>}
        <button ref={toggle} type="button" className="flex h-10 w-10 items-center justify-center rounded-control text-ink hover:bg-surface-secondary lg:hidden"
          aria-expanded={open} aria-controls="public-mobile-navigation" aria-label={open ? 'Close menu' : 'Open menu'} onClick={() => setOpen(value => !value)}>
          {open ? <X size={20} /> : <Menu size={20} />}
        </button>
      </div>
    </div>
    <nav id="public-mobile-navigation" hidden={!open} className="border-t border-border-hairline px-4 py-2 lg:hidden" aria-label="Public navigation">{links}</nav>
  </header>;
}
