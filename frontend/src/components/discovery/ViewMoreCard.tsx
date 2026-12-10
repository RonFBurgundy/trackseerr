import React from 'react';
import { FastForward } from 'lucide-react';
import { MachinedCard } from '@/components/ui';

export interface ViewMoreCardProps {
  onClick: () => void;
  remaining?: number;
  label?: string;
  className?: string;
}

export const ViewMoreCard: React.FC<ViewMoreCardProps> = React.memo(({
  onClick,
  remaining,
  label,
  className = '',
}) => {
  const ariaLabel = label ? `View more ${label}` : 'View more';

  return (
    <MachinedCard
      interactive
      role="button"
      tabIndex={0}
      aria-label={ariaLabel}
      onClick={onClick}
      onKeyDown={(e) => {
        if (e.key === 'Enter' || e.key === ' ') {
          e.preventDefault();
          onClick();
        }
      }}
      className={`group flex flex-col overflow-hidden h-full ${className}`}
    >
      <div className="relative aspect-square w-full bg-[#151515] overflow-hidden flex items-center justify-center">
        <img
          src="/trackseerr-logo.svg"
          alt=""
          loading="lazy"
          decoding="async"
          className="w-1/2 h-1/2 object-contain opacity-20 transition-opacity duration-200 group-hover:opacity-30"
        />
        <FastForward className="absolute h-8 w-8 text-[#e5a00d] drop-shadow-md transition-transform duration-200 group-hover:scale-110" />
      </div>

      <div className="p-3 flex flex-col flex-1 justify-between gap-2">
        <div className="min-w-0">
          <h3 className="font-bold text-xs sm:text-sm text-white truncate">
            {label ?? 'View more'}
          </h3>
          {typeof remaining === 'number' && remaining > 0 && (
            <p className="text-tiny sm:text-xs font-mono text-neutral-400 truncate">
              +{remaining}
            </p>
          )}
        </div>
      </div>
    </MachinedCard>
  );
});

ViewMoreCard.displayName = 'ViewMoreCard';
