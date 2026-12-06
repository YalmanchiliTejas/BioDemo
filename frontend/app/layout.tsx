import type { Metadata, Viewport } from 'next';
import { GeistSans } from 'geist/font/sans';
import './globals.css';

export const metadata: Metadata = {
  title: 'Sievance Diagnostics',
  description: 'Review manufacturing deviations, verify their evidence, and document the next QA check.',
  icons: { icon: '/brand/favicon-transparent.svg' },
};

export const viewport: Viewport = { themeColor: '#0e7490' };

export default function RootLayout({ children }: { children: React.ReactNode }) {
  return <html lang="en" className={GeistSans.variable}><body>{children}</body></html>;
}
