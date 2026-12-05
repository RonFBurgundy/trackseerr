import React, { useCallback, useEffect, useRef, useState } from 'react';
import { ChevronLeft, ChevronRight } from 'lucide-react';
import { TapeTransportBay } from './TapeTransportBay';

export interface TabStripProps extends React.HTMLAttributes<HTMLDivElement> {
  children: React.ReactNode;
  /** Keys share spare width equally on narrow screens (they still scroll if their labels do not fit). */
  fill?: boolean;
  className?: string;
}

/**
 * Recessed bay holding a row of tab keys. Never wraps: on narrow screens it
 * scrolls horizontally and keeps the engaged key in view; from `sm` up the keys
 * sit in a normal row. Pass TapeDeckButton children of one size so the row is
 * uniform in height.
 */
export const TabStrip: React.FC<TabStripProps> = ({
  children,
  fill = false,
  className = '',
  onPointerDown,
  onTouchStart,
  onScroll,
  ...props
}) => {
  const ref = useRef<HTMLDivElement>(null);
  const lastCentredRef = useRef<HTMLElement | null>(null);
  const userInteractingUntilRef = useRef<number>(0);
  const [canLeft, setCanLeft] = useState(false);
  const [canRight, setCanRight] = useState(false);

  const markUserInteraction = () => {
    userInteractingUntilRef.current = Date.now() + 800;
  };

  const updateOverflow = useCallback(() => {
    const strip = ref.current;
    if (!strip) return;
    const nextLeft = strip.scrollLeft > 1;
    const nextRight = strip.scrollLeft + strip.clientWidth < strip.scrollWidth - 1;
    setCanLeft((prev) => (prev === nextLeft ? prev : nextLeft));
    setCanRight((prev) => (prev === nextRight ? prev : nextRight));
  }, []);

  const scrollByDirection = (direction: -1 | 1) => {
    const strip = ref.current;
    if (!strip) return;
    markUserInteraction();
    strip.scrollBy({
      left: direction * strip.clientWidth * 0.7,
      behavior: 'smooth',
    });
  };

  const handlePointerDown = (e: React.PointerEvent<HTMLDivElement>) => {
    markUserInteraction();
    onPointerDown?.(e);
  };

  const handleTouchStart = (e: React.TouchEvent<HTMLDivElement>) => {
    markUserInteraction();
    onTouchStart?.(e);
  };

  const handleScroll = (e: React.UIEvent<HTMLDivElement>) => {
    markUserInteraction();
    updateOverflow();
    onScroll?.(e);
  };

  useEffect(() => {
    const strip = ref.current;
    if (!strip) return;
    updateOverflow();
    if (typeof ResizeObserver === 'undefined') return;
    const observer = new ResizeObserver(() => {
      updateOverflow();
    });
    observer.observe(strip);
    return () => observer.disconnect();
  }, [updateOverflow]);

  useEffect(() => {
    const strip = ref.current;
    if (!strip) return;
    const engaged = strip.querySelector<HTMLElement>('.engaged, [aria-current="page"], [aria-selected="true"]');
    if (!engaged) return;

    if (engaged !== lastCentredRef.current) {
      const isFirstMount = lastCentredRef.current === null;
      lastCentredRef.current = engaged;

      if (!isFirstMount && Date.now() < userInteractingUntilRef.current) {
        return;
      }

      const left = engaged.offsetLeft - (strip.clientWidth - engaged.offsetWidth) / 2;
      strip.scrollTo({
        left: Math.max(0, left),
        behavior: isFirstMount ? 'instant' : 'auto',
      });
    }
  });

  useEffect(() => {
    updateOverflow();
  });

  return (
    <div className={`relative min-w-0 max-w-full ${className}`}>
      <TapeTransportBay
        ref={ref}
        className="tab-strip w-full"
        data-fill={fill ? 'true' : 'false'}
        onPointerDown={handlePointerDown}
        onTouchStart={handleTouchStart}
        onScroll={handleScroll}
        {...props}
      >
        {children}
      </TapeTransportBay>
      {canLeft && (
        <div className="pointer-events-none absolute inset-y-0 left-0 w-8 rounded-l-[4px] bg-gradient-to-r from-[#0d0d0d] to-transparent">
          <button
            type="button"
            tabIndex={-1}
            aria-hidden="true"
            onClick={() => scrollByDirection(-1)}
            className="pointer-events-auto hidden sm:inline-flex absolute top-1/2 -translate-y-1/2 left-0.5 h-6 w-6 items-center justify-center rounded-[3px] border border-[#2a2a2a] bg-[#181818] text-neutral-300 hover:text-white hover:border-[#e5a00d]/60"
          >
            <ChevronLeft className="h-3.5 w-3.5" />
          </button>
        </div>
      )}
      {canRight && (
        <div className="pointer-events-none absolute inset-y-0 right-0 w-8 rounded-r-[4px] bg-gradient-to-l from-[#0d0d0d] to-transparent">
          <button
            type="button"
            tabIndex={-1}
            aria-hidden="true"
            onClick={() => scrollByDirection(1)}
            className="pointer-events-auto hidden sm:inline-flex absolute top-1/2 -translate-y-1/2 right-0.5 h-6 w-6 items-center justify-center rounded-[3px] border border-[#2a2a2a] bg-[#181818] text-neutral-300 hover:text-white hover:border-[#e5a00d]/60"
          >
            <ChevronRight className="h-3.5 w-3.5" />
          </button>
        </div>
      )}
    </div>
  );
};

