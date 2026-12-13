import type { ReactNode } from 'react';

interface ExternalLinkKeyProps {
  href: string;
  label: string;
  icon?: ReactNode;
  title?: string;
  className?: string;
}

/** Labelled pink out-link key (opens another site); sized like the OverflowMenu external trigger. */
export function ExternalLinkKey({ href, label, icon, title, className = '' }: ExternalLinkKeyProps) {
  return (
    <a
      href={href}
      target="_blank"
      rel="noopener noreferrer"
      aria-label={label}
      title={title ?? label}
      className={`tape-deck-btn tape-deck-btn--external relative inline-flex w-full sm:w-auto items-center justify-center gap-1.5 sm:gap-2 font-semibold after:absolute after:content-[''] after:inset-x-0 after:-inset-y-[2px] sm:after:hidden uppercase tracking-wider select-none rounded-[3px] transition-all duration-75 active:translate-y-[2px] text-xs px-2.5 py-1 min-h-[36px] sm:py-1.5 sm:min-h-[32px] focus:outline-none focus-visible:ring-1 focus-visible:ring-[#e5a00d] ${className}`}
    >
      {icon && <span className="inline-flex shrink-0 items-center justify-center">{icon}</span>}
      <span>{label}</span>
    </a>
  );
}
