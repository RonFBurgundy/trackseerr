import React, { useEffect, useState } from 'react';
import { LOADING_MESSAGES, pickLoadingMessage } from '@/lib/loadingMessages';

export const MESSAGE_ROTATE_MS = 10_000;

export interface CassetteGraphicProps {
  width: number;
  height: number;
  spinning?: boolean;
  spoolRotationDeg?: number;
  className?: string;
}

export const CassetteGraphic: React.FC<CassetteGraphicProps> = ({
  width,
  height,
  spinning = false,
  spoolRotationDeg,
  className = '',
}) => {
  const spoolClassName = spinning ? 'cassette-spool' : 'cassette-spool-static';
  const spoolStyle =
    !spinning && spoolRotationDeg !== undefined
      ? { transform: `rotate(${spoolRotationDeg}deg)` }
      : undefined;

  return (
    <svg
      width={width}
      height={height}
      viewBox="0 0 100 64"
      fill="none"
      xmlns="http://www.w3.org/2000/svg"
      aria-hidden="true"
      className={`shrink-0 ${className}`.trim()}
    >
      {/* Outer cassette shell: amber UI accent */}
      <rect
        x="1"
        y="1"
        width="98"
        height="62"
        rx="4"
        ry="4"
        style={{ fill: 'rgb(var(--c-e5a00d))', stroke: 'rgb(var(--c-b87f08))' }}
        strokeWidth="1.2" />

      {/* 4 Corner structural screws: darker amber */}
      <circle cx="5" cy="5" r="1.2" style={{ fill: 'rgb(var(--c-b87f08))', stroke: 'rgb(var(--c-8c6006))' }} strokeWidth="0.4" />
      <circle cx="95" cy="5" r="1.2" style={{ fill: 'rgb(var(--c-b87f08))', stroke: 'rgb(var(--c-8c6006))' }} strokeWidth="0.4" />
      <circle cx="5" cy="59" r="1.2" style={{ fill: 'rgb(var(--c-b87f08))', stroke: 'rgb(var(--c-8c6006))' }} strokeWidth="0.4" />
      <circle cx="95" cy="59" r="1.2" style={{ fill: 'rgb(var(--c-b87f08))', stroke: 'rgb(var(--c-8c6006))' }} strokeWidth="0.4" />

      {/* Lower head bay trapezoid: darker amber */}
      <polygon
        points="18,63 24,53 76,53 82,63"
        style={{ fill: 'rgb(var(--c-b87f08))', stroke: 'rgb(var(--c-8c6006))' }}
        strokeWidth="0.8" />
      {/* Roller / guide holes */}
      <circle cx="28" cy="58" r="2.2" style={{ fill: 'rgb(var(--ink-14))', stroke: 'rgb(var(--c-8c6006))' }} strokeWidth="0.5" />
      <circle cx="72" cy="58" r="2.2" style={{ fill: 'rgb(var(--ink-14))', stroke: 'rgb(var(--c-8c6006))' }} strokeWidth="0.5" />
      <circle cx="50" cy="59" r="1" style={{ fill: 'rgb(var(--c-8c6006))', stroke: 'rgb(var(--c-6d4b05))' }} strokeWidth="0.3" />

      {/* Cassette label sticker: contrasting dark sticker */}
      <rect
        x="8"
        y="7"
        width="84"
        height="42"
        rx="3"
        ry="3"
        style={{ fill: 'rgb(var(--ink-14))', stroke: 'rgb(var(--ink-2a))' }}
        strokeWidth="0.8" />

      {/* Label header: Side A + title write strip + C-90 */}
      <text
        x="12"
        y="13"
        style={{ fill: 'rgb(var(--c-e5a00d))' }}
        fontSize="4.5"
        fontFamily="monospace"
        fontWeight="bold">
        A
      </text>
      <line x1="18" y1="12" x2="68" y2="12" style={{ stroke: 'rgb(var(--ink-33))' }} strokeWidth="0.6" />
      <text
        x="88"
        y="13"
        style={{ fill: 'rgb(var(--ink-a3))' }}
        fontSize="3.2"
        fontFamily="monospace"
        fontWeight="bold"
        textAnchor="end">
        C-90
      </text>

      {/* Amber brand accent stripes on label */}
      <path d="M 8 16 L 92 16" style={{ stroke: 'rgb(var(--c-e5a00d))' }} strokeWidth="2" />
      <path d="M 8 18.5 L 92 18.5" style={{ stroke: 'rgb(var(--c-e5a00d))' }} strokeWidth="0.6" strokeOpacity="0.4" />

      {/* Center cassette window: mid grey outer / lighter inner pane */}
      <rect
        x="22"
        y="21"
        width="56"
        height="22"
        rx="3"
        ry="3"
        style={{ fill: 'rgb(var(--ink-6b))', stroke: 'rgb(var(--ink-4f))' }}
        strokeWidth="0.8" />
      <rect
        x="24"
        y="23"
        width="52"
        height="18"
        rx="2"
        ry="2"
        style={{ fill: 'rgb(var(--ink-8a))' }} />

      {/* Window tape progress ticks */}
      <line x1="46" y1="24.5" x2="46" y2="26.5" style={{ stroke: 'rgb(var(--ink-33))' }} strokeWidth="0.5" />
      <line x1="50" y1="24.5" x2="50" y2="27.5" style={{ stroke: 'rgb(var(--ink-22))' }} strokeWidth="0.6" />
      <line x1="54" y1="24.5" x2="54" y2="26.5" style={{ stroke: 'rgb(var(--ink-33))' }} strokeWidth="0.5" />

      {/* Left tape pack (wound tape - slightly larger) */}
      <circle cx="35" cy="32" r="8.5" style={{ fill: 'rgb(var(--c-241a10))', stroke: 'rgb(var(--c-150f09))' }} strokeWidth="0.6" />

      {/* Right tape pack (slightly smaller) */}
      <circle cx="65" cy="32" r="6.5" style={{ fill: 'rgb(var(--c-241a10))', stroke: 'rgb(var(--c-150f09))' }} strokeWidth="0.6" />

      {/* Tape bridge at bottom */}
      <line x1="35" y1="40.5" x2="65" y2="38.5" style={{ stroke: 'rgb(var(--c-241a10))' }} strokeWidth="1" />

      {/* Left Spool: black with grey spokes and hub */}
      <g className={spoolClassName} style={spoolStyle}>
        <circle cx="35" cy="32" r="4.8" style={{ fill: 'rgb(var(--ink-0a))', stroke: 'rgb(var(--ink-1f))' }} strokeWidth="0.3" />
        {/* 6 radial spokes / tooth slits */}
        <line x1="30.4" y1="32" x2="39.6" y2="32" style={{ stroke: 'rgb(var(--ink-6b))' }} strokeWidth="0.8" />
        <line x1="32.7" y1="28.02" x2="37.3" y2="35.98" style={{ stroke: 'rgb(var(--ink-6b))' }} strokeWidth="0.8" />
        <line x1="32.7" y1="35.98" x2="37.3" y2="28.02" style={{ stroke: 'rgb(var(--ink-6b))' }} strokeWidth="0.8" />
        {/* Spindle hole */}
        <circle cx="35" cy="32" r="2.2" style={{ fill: 'rgb(var(--ink-0a))', stroke: 'rgb(var(--ink-26))' }} strokeWidth="0.3" />
        {/* 6 drive teeth in hole */}
        <line x1="33.5" y1="32" x2="36.5" y2="32" style={{ stroke: 'rgb(var(--ink-6b))' }} strokeWidth="0.6" />
        <line x1="34.25" y1="30.7" x2="35.75" y2="33.3" style={{ stroke: 'rgb(var(--ink-6b))' }} strokeWidth="0.6" />
        <line x1="34.25" y1="33.3" x2="35.75" y2="30.7" style={{ stroke: 'rgb(var(--ink-6b))' }} strokeWidth="0.6" />
        {/* Grey hub center */}
        <circle cx="35" cy="32" r="1" style={{ fill: 'rgb(var(--ink-6b))' }} />
      </g>

      {/* Right Spool: black with grey spokes and hub */}
      <g className={spoolClassName} style={spoolStyle}>
        <circle cx="65" cy="32" r="4.8" style={{ fill: 'rgb(var(--ink-0a))', stroke: 'rgb(var(--ink-1f))' }} strokeWidth="0.3" />
        {/* 6 radial spokes / tooth slits */}
        <line x1="60.4" y1="32" x2="69.6" y2="32" style={{ stroke: 'rgb(var(--ink-6b))' }} strokeWidth="0.8" />
        <line x1="62.7" y1="28.02" x2="67.3" y2="35.98" style={{ stroke: 'rgb(var(--ink-6b))' }} strokeWidth="0.8" />
        <line x1="62.7" y1="35.98" x2="67.3" y2="28.02" style={{ stroke: 'rgb(var(--ink-6b))' }} strokeWidth="0.8" />
        {/* Spindle hole */}
        <circle cx="65" cy="32" r="2.2" style={{ fill: 'rgb(var(--ink-0a))', stroke: 'rgb(var(--ink-26))' }} strokeWidth="0.3" />
        {/* 6 drive teeth in hole */}
        <line x1="63.5" y1="32" x2="66.5" y2="32" style={{ stroke: 'rgb(var(--ink-6b))' }} strokeWidth="0.6" />
        <line x1="64.25" y1="30.7" x2="65.75" y2="33.3" style={{ stroke: 'rgb(var(--ink-6b))' }} strokeWidth="0.6" />
        <line x1="64.25" y1="33.3" x2="65.75" y2="30.7" style={{ stroke: 'rgb(var(--ink-6b))' }} strokeWidth="0.6" />
        {/* Grey hub center */}
        <circle cx="65" cy="32" r="1" style={{ fill: 'rgb(var(--ink-6b))' }} />
      </g>
    </svg>
  );
};

export interface CassetteLoaderProps {
  size?: 'sm' | 'md' | 'lg';
  message?: string;
  className?: string;
}

const SIZES = {
  sm: { width: 64, height: 41 },
  md: { width: 96, height: 61 },
  lg: { width: 140, height: 90 },
} as const;

export const CassetteLoader: React.FC<CassetteLoaderProps> = ({
  size = 'md',
  message,
  className = '',
}) => {
  const [currentMessage, setCurrentMessage] = useState<string>(() => pickLoadingMessage());

  useEffect(() => {
    if (message !== undefined) {
      return;
    }

    const intervalId = window.setInterval(() => {
      setCurrentMessage((prev) => {
        if (LOADING_MESSAGES.length <= 1) {
          return prev;
        }
        let next = pickLoadingMessage();
        while (next === prev) {
          next = pickLoadingMessage();
        }
        return next;
      });
    }, MESSAGE_ROTATE_MS);

    return () => {
      window.clearInterval(intervalId);
    };
  }, [message]);

  const displayMessage = message ?? currentMessage;
  const dimensions = SIZES[size];

  return (
    <div
      role="status"
      aria-live="polite"
      className={`flex flex-col items-center justify-center gap-3 text-center ${className}`.trim()}
    >
      <CassetteGraphic
        width={dimensions.width}
        height={dimensions.height}
        spinning
      />
      <span className="text-xs uppercase tracking-widest text-neutral-400 font-mono select-none">
        {displayMessage}
      </span>
    </div>
  );
};
