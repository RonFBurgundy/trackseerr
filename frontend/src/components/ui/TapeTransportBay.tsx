import React from 'react';

export interface TapeTransportBayProps extends React.HTMLAttributes<HTMLDivElement> {
  children: React.ReactNode;
  className?: string;
}

export const TapeTransportBay = React.forwardRef<HTMLDivElement, TapeTransportBayProps>(({
  children,
  className = '',
  ...props
}, ref) => {
  return (
    <div
      ref={ref}
      className={`tape-transport-bay bg-ink-0d border border-ink-1f shadow-transport-bay rounded-[4px] p-[2px] sm:p-[3px] ${className}`}
      {...props}
    >
      {children}
    </div>
  );
});
TapeTransportBay.displayName = 'TapeTransportBay';
