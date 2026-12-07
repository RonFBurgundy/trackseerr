import React, { useEffect, useState } from 'react';

export interface CoverImageProps
  extends Omit<React.ImgHTMLAttributes<HTMLImageElement>, 'src' | 'onError'> {
  src: string | null | undefined;
  fallback: React.ReactNode;
}

/** Renders an art `<img>` that falls back to `fallback` when `src` is empty or fails to load. */
export const CoverImage: React.FC<CoverImageProps> = ({ src, fallback, ...rest }) => {
  const [failed, setFailed] = useState(false);

  useEffect(() => {
    setFailed(false);
  }, [src]);

  if (!src || failed) {
    return <>{fallback}</>;
  }

  return <img {...rest} src={src} onError={() => setFailed(true)} />;
};
