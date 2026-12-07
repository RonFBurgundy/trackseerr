import React, { useEffect, useRef } from 'react';

export interface FoldAwayProps {
  folded: boolean;
  children: React.ReactNode;
  className?: string;
}

/**
 * Smoothly collapses its children to zero height using CSS grid-template-rows,
 * marking the hidden content aria-hidden and inert while folded.
 */
export const FoldAway: React.FC<FoldAwayProps> = ({ folded, children, className = '' }) => {
  const rootRef = useRef<HTMLDivElement | null>(null);

  useEffect(() => {
    if (rootRef.current) {
      rootRef.current.inert = folded;
    }
  }, [folded]);

  return (
    <div
      ref={rootRef}
      className={`shrink-0 grid transition-[grid-template-rows] duration-300 ease-[cubic-bezier(0.22,1,0.36,1)] motion-reduce:transition-none ${
        folded ? 'grid-rows-[0fr]' : 'grid-rows-[1fr]'
      } ${className}`}
      aria-hidden={folded || undefined}
    >
      <div
        className={`min-h-0 overflow-hidden transition-opacity duration-300 motion-reduce:transition-none ${
          folded ? 'opacity-0' : 'opacity-100'
        }`}
      >
        {children}
      </div>
    </div>
  );
};
