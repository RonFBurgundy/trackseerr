import React, { useRef } from 'react';
import { FastForward, Rewind } from 'lucide-react';
import { TapeDeckButton } from '@/components/ui';
import { useRowPager } from '@/hooks';

export interface FeedRowFrameProps {
  rowKey: string;
  title: string;
  isFocused: boolean;
  registerRowRef: (key: string, el: HTMLElement | null) => void;
  /** Called when the scroller nears its end (infinite rows). */
  onNearEnd?: () => void;
  /** Render children as one full-width line instead of the card grid (empty and prompt states). */
  fullWidth?: boolean;
  children: React.ReactNode;
}

const GRID_CLASS =
  'grid grid-flow-col gap-3 sm:gap-4 auto-cols-[calc((100%-2*0.75rem)/3)] sm:auto-cols-[calc((100%-3*1rem)/4)] md:auto-cols-[calc((100%-4*1rem)/5)] lg:auto-cols-[calc((100%-5*1rem)/6)] xl:auto-cols-[calc((100%-6*1rem)/7)] 2xl:auto-cols-[calc((100%-7*1rem)/8)]';
const SCROLL_CLASS =
  'overflow-x-auto overscroll-x-contain [@media(pointer:fine)]:snap-x [@media(pointer:fine)]:snap-mandatory [-webkit-overflow-scrolling:touch] scroll-smooth motion-reduce:scroll-auto [scrollbar-width:none] [&::-webkit-scrollbar]:hidden';

/** Shared Discover row chrome: focus-swapped title, dimming, arrow buttons and the snap-scrolling card grid. */
export const FeedRowFrame: React.FC<FeedRowFrameProps> = ({
  rowKey,
  title,
  isFocused,
  registerRowRef,
  onNearEnd,
  fullWidth = false,
  children,
}) => {
  const trackRef = useRef<HTMLDivElement | null>(null);
  const { canLeft, canRight, page } = useRowPager(trackRef, onNearEnd);

  const titleFontSize = `clamp(1.25rem, calc(100cqi / ${Math.max(title.length, 8) * 0.62}), 3.75rem)`;

  return (
    <section ref={(el) => registerRowRef(rowKey, el)} className="min-w-0 [container-type:inline-size]">
      <h2
        style={{ fontSize: titleFontSize }}
        className={`font-black uppercase tracking-tight leading-none select-none whitespace-nowrap overflow-hidden relative transition-[opacity,color,filter] duration-300 ease-out motion-reduce:transition-none ${
          isFocused
            ? 'z-0 text-white/10'
            : 'z-20 text-white/80 [text-shadow:0_2px_12px_rgba(0,0,0,0.85)] pointer-events-none'
        }`}
      >
        {title}
      </h2>

      <div
        style={{ marginTop: `calc(-0.45 * ${titleFontSize})` }}
        className={`flex items-stretch gap-1 min-w-0 max-w-full relative z-10 transition-[opacity,color,filter] duration-300 ease-out motion-reduce:transition-none ${
          isFocused ? 'opacity-100' : 'opacity-40 saturate-50'
        }`}
      >
        <TapeDeckButton
          size="sm"
          type="button"
          tabIndex={-1}
          aria-hidden="true"
          title={`Scroll ${title} left`}
          disabled={!canLeft}
          onClick={() => page('left')}
          icon={<Rewind className="h-4 w-4 fill-current" />}
          className="hidden sm:inline-flex shrink-0 px-2 self-center"
        />
        <div className="relative min-w-0 flex-1">
          <div ref={trackRef} className={fullWidth ? SCROLL_CLASS : `${GRID_CLASS} ${SCROLL_CLASS}`}>
            {children}
          </div>
          {canLeft && (
            <div className="pointer-events-none absolute inset-y-0 left-0 w-8 bg-gradient-to-r from-[#0a0a0a] to-transparent" />
          )}
          {canRight && (
            <div className="pointer-events-none absolute inset-y-0 right-0 w-8 bg-gradient-to-l from-[#0a0a0a] to-transparent" />
          )}
        </div>
        <TapeDeckButton
          size="sm"
          type="button"
          tabIndex={-1}
          aria-hidden="true"
          title={`Scroll ${title} right`}
          disabled={!canRight}
          onClick={() => page('right')}
          icon={<FastForward className="h-4 w-4 fill-current" />}
          className="hidden sm:inline-flex shrink-0 px-2 self-center"
        />
      </div>
    </section>
  );
};
