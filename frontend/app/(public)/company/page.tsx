import type { Metadata } from 'next';
import { DataHandlingNote } from '@/components/demo/DataHandlingNote';
import { PublicSiteFooter } from '@/components/shell/PublicSiteFooter';
import { PublicSiteHeader } from '@/components/shell/PublicSiteHeader';
import { CONTACT_URL, PRIVACY_URL, TERMS_URL } from '@/components/shell/public-site-links';

export const metadata: Metadata = { title: 'Company information' };

export default function CompanyPage() {
  return <div className="min-h-screen bg-canvas">
    <PublicSiteHeader />
    <main className="mx-auto max-w-3xl space-y-8 px-5 py-10 sm:px-8">
      <h1 className="font-display text-4xl font-medium">Company information</h1>
      <section id="privacy" className="scroll-mt-24 space-y-3">
        <h2 className="text-xl font-semibold">Privacy</h2>
        {PRIVACY_URL ? <a className="text-brand-teal underline" href={PRIVACY_URL}>Read the privacy policy</a> : <DataHandlingNote />}
      </section>
      <section id="terms" className="scroll-mt-24 space-y-3">
        <h2 className="text-xl font-semibold">Terms</h2>
        {TERMS_URL ? <a className="text-brand-teal underline" href={TERMS_URL}>Read the terms of use</a>
          : <p className="text-sm text-text-secondary">Terms of use are unavailable here. <a className="text-brand-teal underline" href="#contact">Contact Sievance</a> for the terms applicable to your workspace.</p>}
      </section>
      <section id="contact" className="scroll-mt-24 space-y-3">
        <h2 className="text-xl font-semibold">Contact</h2>
        {CONTACT_URL ? <a className="text-brand-teal underline" href={CONTACT_URL}>Contact Sievance</a>
          : <p className="text-sm text-text-secondary">For workspace access or support, contact your organization administrator. A public contact link is unavailable on this deployment.</p>}
      </section>
    </main>
    <PublicSiteFooter />
  </div>;
}
