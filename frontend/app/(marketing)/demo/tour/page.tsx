import { PublicSiteHeader } from '@/components/shell/PublicSiteHeader';
import { PublicSiteFooter } from '@/components/shell/PublicSiteFooter';
import { PlatformTour } from '@/components/demo/PlatformTour';

export default function DemoTourPage() {
  return <><PublicSiteHeader /><main className="min-h-screen bg-canvas px-5 py-6 sm:px-10">
    <div className="mx-auto max-w-6xl pb-12"><PlatformTour /></div>
  </main><PublicSiteFooter /></>;
}
