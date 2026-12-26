import React, { useId } from 'react';
import { Check } from 'lucide-react';

export interface SelectionCheckboxProps {
  id?: string;
  checked: boolean;
  /** Locked while a server-side "select all" is active (the server takes no per-row exclusions). */
  disabled?: boolean;
  label: string;
  /** Form name; defaults to `select-item`. */
  name?: string;
  onChange: () => void;
  /** Flow with the layout (rows) instead of overlaying a tile corner. */
  inline?: boolean;
  className?: string;
}

/** 36px touch target checkbox with an 18px machined indicator. Overlays a tile's top-left corner (parent must be `relative`) unless `inline`. */
export const SelectionCheckbox: React.FC<SelectionCheckboxProps> = ({
  id,
  checked,
  disabled = false,
  label,
  name = 'select-item',
  onChange,
  inline = false,
  className = '',
}) => {
  const autoId = useId();
  const inputId = id ?? autoId;

  const boxStateClass = checked
    ? 'border-[#e5a00d] bg-[#e5a00d]'
    : inline
    ? `border-[#3a3a3a] bg-[#0d0d0d] ${disabled ? '' : 'group-hover:border-[#5a5a5a]'}`
    : `border-white/40 bg-black/60 ${disabled ? '' : 'group-hover:border-white/70'}`;

  return (
    <label
      onClick={(e) => e.stopPropagation()}
      className={`group ${inline ? 'relative shrink-0' : 'absolute top-1 left-1 z-10'} flex h-9 w-9 items-center justify-center ${
        disabled ? 'cursor-not-allowed' : 'cursor-pointer'
      } ${className}`}
    >
      <input
        id={inputId}
        name={name}
        type="checkbox"
        checked={checked}
        disabled={disabled}
        onChange={onChange}
        aria-label={label}
        className="sr-only peer"
      />
      <span
        aria-hidden="true"
        className={`flex h-[18px] w-[18px] items-center justify-center rounded-[3px] border shadow-[inset_0_1px_2px_rgba(0,0,0,0.6)] transition-colors duration-100 ease-in-out peer-focus-visible:ring-1 peer-focus-visible:ring-[#e5a00d] peer-focus-visible:ring-offset-1 peer-focus-visible:ring-offset-black ${
          disabled ? 'opacity-40' : ''
        } ${boxStateClass}`}
      >
        {checked && <Check className="h-3 w-3 text-black" strokeWidth={3} />}
      </span>
    </label>
  );
};
