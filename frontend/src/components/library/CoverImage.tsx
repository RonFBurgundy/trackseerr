import React, { useEffect, useState } from 'react';
import { useScrollSettled } from '@/hooks/useScrollSettled';

export interface CoverImageProps
  extends Omit<React.ImgHTMLAttributes<HTMLImageElement>, 'src' | 'onError'> {
  src: string | null | undefined;
  fallback: React.ReactNode;
}

/**
 * Renders an art `<img>` that falls back to `fallback` when `src` is empty or fails to load,
 * defaults to `loading="lazy"`, `decoding="async"`, `fetchPriority="low"`, and defers setting
 * `src` until fast list scrolling settles (never unsetting an image once it has started loading).
 */
export const CoverImage: React.FC<CoverImageProps> = ({
  src,
  fallback,
  loading = 'lazy',
  decoding = 'async',
  fetchPriority = 'low',
  ...rest
}) => {
  const settled = useScrollSettled();
  const [failed, setFailed] = useState(false);
  const [releasedSrc, setReleasedSrc] = useState<string | null>(() => (src && settled ? src : null));

  useEffect(() => {
    setFailed(false);
  }, [src]);

  useEffect(() => {
    if (!src) {
      setReleasedSrc(null);
    } else if (settled) {
      setReleasedSrc(src);
    }
  }, [src, settled]);

  if (!src || failed || releasedSrc !== src) {
    return <>{fallback}</>;
  }

  return (
    <img
      {...rest}
      src={releasedSrc}
      loading={loading}
      decoding={decoding}
      fetchPriority={fetchPriority}
      onError={() => setFailed(true)}
    />
  );
};
