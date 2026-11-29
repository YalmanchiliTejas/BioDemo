import Link from 'next/link';
import type { Metadata } from 'next';
import { PublicSiteHeader } from '@/components/shell/PublicSiteHeader';
import { PublicSiteFooter } from '@/components/shell/PublicSiteFooter';
import FreezeDryingStudy from '@/components/process/FreezeDryingStudy';

export const metadata: Metadata = {
  title: {absolute:'Freeze-drying: agent vs. agent + mechanistic model | Sievance'},
  description:'Explore a controlled synthetic comparison of an agent with and without a revised freeze-drying model. Results, interactive graphs, heat and mass balances, and reproducible evidence.',
};

export default function FreezeDryingCaseStudyPage() {
  return <div className="min-h-screen bg-canvas text-text-primary">
    <a href="#freeze-drying-content" className="sr-only focus:not-sr-only">Skip to study results</a>
    <PublicSiteHeader />
    <main id="freeze-drying-content" className="mx-auto max-w-[1200px] px-5 py-9 sm:px-8 sm:py-12"><nav aria-label="Breadcrumb" className="mb-6 text-sm text-text-secondary">
      <ol className="flex flex-wrap items-center gap-2"><li><Link href="/case-studies/" className="text-brand-teal underline-offset-2 hover:underline">Case studies</Link></li>
        <li aria-hidden="true">›</li><li aria-current="page">Freeze-drying</li></ol>
    </nav><FreezeDryingStudy /></main>
    <PublicSiteFooter><p>Synthetic research comparison. No equipment was operated. These proposals are not approved manufacturing actions.</p></PublicSiteFooter>
  </div>;
}
