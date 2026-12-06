import { useRef } from 'react';

/**
 * Hysteresis for `fits` to break the rail-padding feedback loop:
 * showing the scrubber rail adds right padding (and hides the native scrollbar),
 * which narrows the grid, shrinks square tiles, and can make `contentHeight`
 * drop back below `viewportHeight + 1`, hiding the rail and repeating the cycle.
 */
export function useStickyFits(contentHeight: number, viewportHeight: number, slackPx: number): boolean {
  const prevFitsRef = useRef<boolean>(true);

  if (viewportHeight === 0) {
    prevFitsRef.current = true;
    return true;
  }

  if (contentHeight <= 0) {
    const plain = contentHeight <= viewportHeight + 1;
    prevFitsRef.current = plain;
    return plain;
  }

  if (contentHeight > viewportHeight + 1) {
    prevFitsRef.current = false;
  } else if (contentHeight <= viewportHeight - slackPx) {
    prevFitsRef.current = true;
  }

  return prevFitsRef.current;
}
