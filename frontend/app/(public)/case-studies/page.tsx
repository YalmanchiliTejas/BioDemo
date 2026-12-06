import type { Metadata } from 'next';
import { PublicSiteHeader } from '@/components/shell/PublicSiteHeader';
import { PublicSiteFooter } from '@/components/shell/PublicSiteFooter';
import CaseStudies from '@/components/process/CaseStudies';

export const metadata: Metadata = {
  title: { absolute: 'Case studies | Sievance' },
  description: 'Explore the freeze-drying comparison of an agent with and without a revised physical model, with interactive results, methods and reproducible evidence. No account required.',
};

export default function PublicCaseStudies() {
  return <div className="min-h-screen bg-canvas text-text-primary">
    <a href="#case-study-content" className="sr-only focus:not-sr-only">Skip to case studies</a>
    <PublicSiteHeader />
    <main id="case-study-content" className="mx-auto max-w-[1200px] px-5 py-8 sm:px-8 sm:py-10"><CaseStudies/></main>
    <PublicSiteFooter><p>Published evidence, simulated outcomes and live product runs are labeled separately. No production changes are authorized by these examples.</p></PublicSiteFooter>
  </div>;
}
