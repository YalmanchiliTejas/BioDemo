export const PUBLIC_NAV = [
  { href: '/#platform', label: 'Platform' },
  { href: '/#physics', label: 'Physics models' },
  { href: '/case-studies/', label: 'Case studies' },
  { href: '/#how', label: 'How it works' },
  { href: '/demo/', label: 'Live demo' },
] as const;

export const PRIVACY_URL = process.env.NEXT_PUBLIC_PRIVACY_URL || '';
export const TERMS_URL = process.env.NEXT_PUBLIC_TERMS_URL || '';
export const CONTACT_URL = process.env.NEXT_PUBLIC_CONTACT_URL || '';
