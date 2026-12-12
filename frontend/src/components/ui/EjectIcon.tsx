import React from 'react';

export interface EjectIconProps {
  className?: string;
}

/** Tape or CD eject glyph (triangle over a bar), drawn to lucide's conventions so it sizes like the other icons. */
export const EjectIcon: React.FC<EjectIconProps> = ({ className }) => (
  <svg
    xmlns="http://www.w3.org/2000/svg"
    viewBox="0 0 24 24"
    fill="none"
    stroke="currentColor"
    strokeWidth={2}
    strokeLinecap="round"
    strokeLinejoin="round"
    className={className}
    aria-hidden="true"
  >
    <path d="M5 15 12 5l7 10z" />
    <path d="M5 20h14" />
  </svg>
);
