import React from 'react';

export interface SettingHelpProps {
  children: React.ReactNode;
  more?: React.ReactNode;
}

/** Concise one-line setting description with an optional native "More" disclosure for longer detail. */
export const SettingHelp: React.FC<SettingHelpProps> = ({ children, more }) => (
  <>
    <p className="text-tiny font-mono text-neutral-500 mt-1">{children}</p>
    {more && (
      <details className="mt-1 text-tiny">
        <summary className="cursor-pointer select-none font-mono text-neutral-500 hover:text-neutral-300">
          More
        </summary>
        <p className="mt-1 text-tiny font-mono text-neutral-500">{more}</p>
      </details>
    )}
  </>
);
