import React from 'react';

export interface MachinedCardProps extends React.HTMLAttributes<HTMLDivElement> {
  children: React.ReactNode;
  className?: string;
  interactive?: boolean;
}

export const MachinedCard: React.FC<MachinedCardProps> = ({
  children,
  className = '',
  interactive = false,
  ...props
}) => {
  return (
    <div
      className={`bg-ink-14 border border-ink-22 rounded-[4px] transition-all duration-150 ${
        interactive
          ? 'hover:border-ink-2a hover:bg-ink-1c hover:shadow-[0_4px_12px_rgba(0,0,0,0.5)] cursor-pointer'
          : ''
      } ${className}`}
      {...props}
    >
      {children}
    </div>
  );
};
