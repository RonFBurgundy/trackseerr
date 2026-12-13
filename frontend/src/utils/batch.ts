/** Server cap on bulk album endpoints (`album_ids: max_length=500`). */
export const BULK_ALBUM_BATCH_SIZE = 500;

/** Splits `items` into contiguous slices of at most `size` elements. */
export function chunkArray<T>(items: ReadonlyArray<T>, size: number = BULK_ALBUM_BATCH_SIZE): T[][] {
  const chunks: T[][] = [];
  for (let i = 0; i < items.length; i += size) {
    chunks.push(items.slice(i, i + size));
  }
  return chunks;
}

/** Appends how many albums were already done to a chunked bulk action's error message. */
export function partialFailure(message: string, done: number): string {
  return done > 0 ? `${message} (${done.toLocaleString()} ${done === 1 ? 'album' : 'albums'} done before it stopped)` : message;
}
