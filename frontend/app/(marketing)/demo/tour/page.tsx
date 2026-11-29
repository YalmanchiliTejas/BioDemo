import Link from 'next/link';
import { BrandMark } from '@/components/shell/BrandMark';
import { PlatformTour } from '@/components/demo/PlatformTour';

export default function DemoTourPage() {
  return <main className="min-h-screen bg-canvas px-5 py-6 sm:px-10">
    <header className="mx-auto mb-10 flex max-w-6xl items-center justify-between gap-4">
      <BrandMark href="/" />
      <Link href="/demo/" className="text-sm text-brand-teal hover:underline">Live demo</Link>
    </header>
    <div className="mx-auto max-w-6xl pb-12"><PlatformTour /></div>
  </main>;
}
