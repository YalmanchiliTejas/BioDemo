import { HeroTour } from '@/components/landing/HeroTour';
import { Closing, How, Physics, Platform, Problem, RealData, Systems, UsesRoll } from '@/components/landing/Sections';
import { CaseStudies } from '@/components/landing/CaseStudies';
import { PublicSiteHeader } from '@/components/shell/PublicSiteHeader';
import { PublicSiteFooter } from '@/components/shell/PublicSiteFooter';

export default function LandingPage() {
  return (
    <div className="lp font-sans text-ink">
      <PublicSiteHeader />
      <main className="bg-canvas">
        <HeroTour />
        <Platform />
        <RealData />
        <UsesRoll />
        <Physics />
        <CaseStudies />
        <How />
        <Problem />
        <Systems />
        <Closing />
      </main>
      <PublicSiteFooter>
        <p>Workspace screens use a synthetic campaign (Aster Biologics, CMP-26-10). No workspace values come from a real facility. Demo deliveries use the CHO cultivation dataset, <a href="https://doi.org/10.5281/zenodo.20829178" className="underline">Zenodo record 20829178</a>, CC BY 4.0. Physics results come from the operating-challenges and physics-improvements reports of 28 October 2026. Not a validated GxP system.</p>
        <p>Photos via Wikimedia Commons, shown in greyscale. “BTEC Bioreactors” by RickLawless, CC BY 3.0. “Bioreactor Akureyri” by Fribbi, public domain. “Bioreactor in operation” by Habin Zhang, CC BY-SA 4.0.</p>
      </PublicSiteFooter>
    </div>
  );
}
