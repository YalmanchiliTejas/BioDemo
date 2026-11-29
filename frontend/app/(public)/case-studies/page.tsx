import type { Metadata } from 'next';
import { PublicStudyNav } from '@/components/shell/PublicStudyNav';
import CaseStudies from '@/components/process/CaseStudies';

export const metadata: Metadata = {
  title: { absolute: 'Case studies | Sievance' },
  description: 'Explore the freeze-drying comparison of an agent with and without a revised physical model, with interactive results, methods and reproducible evidence. No account required.',
};

export default function PublicCaseStudies() {
  return <div className="min-h-screen bg-canvas text-text-primary">
    <a href="#case-study-content" className="sr-only focus:not-sr-only">Skip to case studies</a>
    <PublicStudyNav index />
    <main id="case-study-content" className="mx-auto max-w-[1200px] px-5 py-8 sm:px-8 sm:py-10"><CaseStudies/></main>
    <footer className="border-t border-border-hairline px-5 py-6 text-center text-xs leading-5 text-text-secondary">Published evidence, simulated outcomes and live product runs are labeled separately. No production changes are authorized by these examples.</footer>
  </div>;
}
