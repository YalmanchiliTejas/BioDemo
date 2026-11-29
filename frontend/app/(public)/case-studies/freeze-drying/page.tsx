import type { Metadata } from 'next';
import { PublicStudyNav } from '@/components/shell/PublicStudyNav';
import FreezeDryingStudy from '@/components/process/FreezeDryingStudy';

export const metadata: Metadata = {
  title: {absolute:'Freeze-drying: agent vs. agent + mechanistic model | Sievance'},
  description:'Explore a controlled synthetic comparison of an agent with and without a revised freeze-drying model. Results, interactive graphs, heat and mass balances, and reproducible evidence.',
};

export default function FreezeDryingCaseStudyPage() {
  return <div className="min-h-screen bg-canvas text-text-primary">
    <a href="#freeze-drying-content" className="sr-only focus:not-sr-only">Skip to study results</a>
    <PublicStudyNav />
    <main id="freeze-drying-content" className="mx-auto max-w-[1200px] px-5 py-9 sm:px-8 sm:py-12"><FreezeDryingStudy/></main>
    <footer className="mt-10 px-5 py-6 text-center text-xs leading-5 text-text-secondary">Synthetic research comparison. No equipment was operated. These proposals are not approved manufacturing actions.</footer>
  </div>;
}
