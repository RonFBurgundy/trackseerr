import React, { useState } from 'react';
import { ChevronRight } from 'lucide-react';

export interface SettingHelpProps {
  children: React.ReactNode;
  more?: React.ReactNode;
}

/** Concise one-line setting description with an inline collapsible "More" disclosure for extra detail. */
export const SettingHelp: React.FC<SettingHelpProps> = ({ children, more }) => {
  const [open, setOpen] = useState(false);

  return (
    <div className="mt-1">
      <p className="text-tiny font-mono text-neutral-500">
        {children}
        {more && (
          <button
            type="button"
            aria-expanded={open}
            onClick={() => setOpen((prev) => !prev)}
            className="ml-1.5 inline-flex items-center gap-0.5 align-baseline font-mono text-tiny text-neutral-400 hover:text-[#e5a00d] transition-colors"
          >
            <ChevronRight
              aria-hidden="true"
              className={`h-3 w-3 shrink-0 transition-transform duration-100 ${open ? 'rotate-90 text-[#e5a00d]' : ''}`}
            />
            <span>{open ? 'Less' : 'More'}</span>
          </button>
        )}
      </p>
      {more && open && (
        <p className="mt-1.5 pl-2.5 border-l border-[#2a2a2a] text-tiny font-mono text-neutral-400">
          {more}
        </p>
      )}
    </div>
  );
};
