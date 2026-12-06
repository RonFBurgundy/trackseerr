import React from 'react';

export interface PathDiff {
  prefix: string;
  changed: string;
  suffix: string;
}

/** Split `proposed` into the part shared with `current` (prefix/suffix) and the differing middle. */
export function diffPaths(current: string, proposed: string): PathDiff {
  const max = Math.min(current.length, proposed.length);
  let start = 0;
  while (start < max && current[start] === proposed[start]) start += 1;
  let end = 0;
  while (
    end < max - start &&
    current[current.length - 1 - end] === proposed[proposed.length - 1 - end]
  ) {
    end += 1;
  }
  return {
    prefix: proposed.slice(0, start),
    changed: proposed.slice(start, proposed.length - end),
    suffix: proposed.slice(proposed.length - end),
  };
}

export function splitPath(filePath: string): { dir: string; name: string } {
  const sep = Math.max(filePath.lastIndexOf('/'), filePath.lastIndexOf('\\'));
  if (sep === -1) return { dir: '', name: filePath };
  return {
    dir: filePath.slice(0, sep),
    name: filePath.slice(sep + 1),
  };
}

export const DIFF_MARK_CLASS = 'rounded-[2px] bg-[#e5a00d]/25 px-0.5 font-semibold text-[#ffc94d]';

export const DiffMark: React.FC<{ diff: PathDiff }> = ({ diff }) => (
  <>
    {diff.prefix}
    {diff.changed && <mark className={DIFF_MARK_CLASS}>{diff.changed}</mark>}
    {diff.suffix}
  </>
);
