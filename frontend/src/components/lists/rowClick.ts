import type React from 'react';

const INTERACTIVE_SELECTOR = 'button,a,label,input,select,textarea,[role="switch"],[role="menu"],[role="menuitem"],[data-row-control]';

/**
 * True when a click on a row should toggle it: it did not land on an interactive control
 * (buttons, links, labels, inputs, switches, `[data-row-control]`) and the user is not selecting text.
 */
export function isRowToggleClick(e: React.MouseEvent<HTMLElement>): boolean {
  if (e.target instanceof Element && e.target.closest(INTERACTIVE_SELECTOR)) return false;
  const selected = typeof window !== 'undefined' ? window.getSelection()?.toString() ?? '' : '';
  return selected.length === 0;
}
