export function formatSpineDate(releaseDate: string | null | undefined): string | null {
  if (!releaseDate) return null;
  const match = /^(\d{4})-(\d{2})-(\d{2})/.exec(releaseDate);
  const date = match
    ? new Date(Number(match[1]), Number(match[2]) - 1, Number(match[3]))
    : new Date(releaseDate);
  if (Number.isNaN(date.getTime())) return releaseDate;

  const includeYear = date.getFullYear() !== new Date().getFullYear();
  return new Intl.DateTimeFormat(undefined, {
    month: 'short',
    day: 'numeric',
    ...(includeYear ? { year: 'numeric' } : {}),
  })
    .format(date)
    .toUpperCase();
}
