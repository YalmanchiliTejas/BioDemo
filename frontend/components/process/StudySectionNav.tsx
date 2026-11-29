'use client';

import { useEffect, useRef, useState } from 'react';

const sections = [
  ['results', 'Results'], ['budget', 'Budget sensitivity'], ['decision-example', 'A decision in detail'],
  ['model-math', 'Model & mathematics'], ['evidence', 'Evidence & downloads'],
] as const;

export function StudySectionNav() {
  const [active, setActive] = useState<string>('results');
  const nav = useRef<HTMLElement>(null);
  useEffect(() => {
    let frame = 0;
    const update = () => {
      frame = 0;
      const navHeight = nav.current?.getBoundingClientRect().height ?? 0;
      const firstSection = document.getElementById(sections[0][0]);
      const scrollMargin = firstSection ? parseFloat(getComputedStyle(firstSection).scrollMarginTop) : 0;
      const boundary = Math.max(scrollMargin + 2, navHeight + 78);
      const visible = [...sections].reverse().find(([id]) => (document.getElementById(id)?.getBoundingClientRect().top ?? Infinity) <= boundary);
      setActive(visible?.[0] ?? 'results');
    };
    const schedule = () => { if (!frame) frame = requestAnimationFrame(update); };
    update();
    window.addEventListener('scroll', schedule, { passive: true });
    window.addEventListener('resize', schedule);
    return () => {
      window.removeEventListener('scroll', schedule);
      window.removeEventListener('resize', schedule);
      cancelAnimationFrame(frame);
    };
  }, []);

  return <nav ref={nav} aria-label="Freeze-drying study sections" className="study-section-nav sticky top-16 z-20 my-5 flex flex-wrap gap-1 border-y border-border-hairline bg-canvas py-2 text-xs font-medium">
    {sections.map(([id, label]) => <a key={id} href={`#${id}`} aria-current={active === id ? 'location' : undefined}
      className={`rounded-control px-3 py-2 hover:bg-surface-secondary hover:text-brand-teal-dark ${active === id ? 'bg-brand-teal-light text-brand-teal-dark' : 'text-text-secondary'}`}>{label}</a>)}
  </nav>;
}
