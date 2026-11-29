import Link from 'next/link';

export function PublicStudyNav({ index = false }: { index?: boolean }) {
  return <header className="border-b border-border-hairline bg-surface">
    <nav aria-label="Public navigation" className="mx-auto flex max-w-[1440px] flex-wrap items-center justify-between gap-x-5 gap-y-3 px-5 py-4 sm:px-8">
      <Link href="/" className="flex items-center gap-2 text-sm font-semibold tracking-wider">
        <img src="/brand/symbol-transparent.png" alt="" width={28} height={28} />SIEVANCE
      </Link>
      <div className="flex flex-wrap items-center gap-4 text-xs font-medium sm:text-sm">
        <Link href="/case-studies/" aria-current={index ? 'page' : undefined} className="text-text-secondary hover:text-brand-teal">Case studies</Link>
        <Link href="/demo/" className="text-text-secondary hover:text-brand-teal">Live demo</Link>
        <Link href="/sign-in/" className="whitespace-nowrap rounded-control bg-brand-teal px-3 py-2 text-white hover:bg-brand-teal-dark">Sign in</Link>
      </div>
    </nav>
  </header>;
}
