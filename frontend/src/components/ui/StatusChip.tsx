import React from 'react';

/**
 * Standard site-wide status badge tones:
 * - `attention`: needs the user — missing, wanted, needs review
 * - `success`: done / have — owned, complete, matched, fixed, imported
 * - `error`: failed, rejected, blocked
 * - `info`: in motion / waiting — monitored, searching, downloading, queued, pending, awaiting approval
 * - `neutral`: plain fact — source, format, type, unmonitored
 * - `off`: ignored, excluded, disabled
 * - `collecting`: you're buying or ripping it (Getting it myself)
 */
export type StatusTone = 'attention' | 'success' | 'error' | 'info' | 'neutral' | 'off' | 'collecting';

export interface StatusChipProps {
  tone?: StatusTone;
  solid?: boolean;
  title?: string;
  expandable?: boolean;
  children: React.ReactNode;
  className?: string;
}

const TONE_CLASSES: Record<StatusTone, string> = {
  attention: 'border-amber/50 bg-amber/10 text-amber',
  success: 'border-status-success/40 bg-status-success/10 text-status-success',
  error: 'border-status-error/50 bg-status-error/10 text-status-error',
  info: 'border-status-info/40 bg-status-info/10 text-status-info',
  neutral: 'border-[#2a2a2a] bg-neutral-800 text-neutral-300',
  off: 'border-[#2a2a2a] bg-transparent text-neutral-500',
  collecting: 'border-status-collecting/40 bg-status-collecting/10 text-status-collecting',
};

const SOLID_TONE_CLASSES: Record<StatusTone, string> = {
  attention: 'bg-amber text-black border-amber',
  success: 'bg-status-success text-black border-status-success',
  info: 'bg-status-info text-black border-status-info',
  error: 'bg-status-error text-white border-status-error',
  neutral: 'bg-neutral-800 text-neutral-100 border-neutral-700',
  off: 'bg-neutral-900 text-neutral-400 border-neutral-800',
  collecting: 'bg-status-collecting text-black border-status-collecting',
};

export const StatusChip: React.FC<StatusChipProps> = React.memo(({
  tone = 'neutral',
  solid = false,
  title,
  expandable = false,
  children,
  className = '',
}) => {
  const [open, setOpen] = React.useState(false);
  const toneClasses = (solid ? SOLID_TONE_CLASSES : TONE_CLASSES)[tone];

  if (expandable) {
    const resolvedTitle = typeof children === 'string' ? children : title;
    return (
      <button
        type="button"
        aria-expanded={open}
        title={resolvedTitle}
        onClick={(e) => {
          e.stopPropagation();
          setOpen((prev) => !prev);
        }}
        className={`inline-flex items-center gap-1 shrink rounded-[3px] border px-1.5 py-0 text-micro font-mono font-bold uppercase tracking-wider leading-none cursor-pointer focus:outline-none focus-visible:ring-1 focus-visible:ring-[#e5a00d] [&_svg]:h-[1.2em] [&_svg]:w-[1.2em] [&_svg]:shrink-0 ${open ? 'h-auto py-[0.3em] leading-tight' : 'h-[1.8em] max-w-[11rem] sm:max-w-[18rem] whitespace-nowrap'} ${toneClasses} ${className}`}
      >
        <span className={open ? 'min-w-0 whitespace-normal break-words text-left' : 'inline-flex items-center gap-1 truncate min-w-0'}>
          {children}
        </span>
      </button>
    );
  }

  return (
    <span
      title={title}
      className={`inline-flex items-center h-[1.8em] gap-1 shrink-0 whitespace-nowrap rounded-[3px] border px-1.5 py-0 text-micro font-mono font-bold uppercase tracking-wider leading-none [&_svg]:h-[1.2em] [&_svg]:w-[1.2em] [&_svg]:shrink-0 ${toneClasses} ${className}`}
    >
      <span className="inline-flex items-center gap-1 truncate min-w-0">{children}</span>
    </span>
  );
});

StatusChip.displayName = 'StatusChip';
