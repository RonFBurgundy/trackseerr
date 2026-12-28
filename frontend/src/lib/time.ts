let displayTimeZone: string | undefined;

/**
 * Sets the active IANA display time zone for the UI.
 * Empty values or zones rejected by `Intl.DateTimeFormat` clear the override so the browser's zone is used.
 */
export function setDisplayTimeZone(tz: string | null | undefined): void {
  const trimmed = tz?.trim();
  if (!trimmed) {
    displayTimeZone = undefined;
    return;
  }
  try {
    new Intl.DateTimeFormat(undefined, { timeZone: trimmed });
    displayTimeZone = trimmed;
  } catch (err) {
    if (err instanceof RangeError) {
      displayTimeZone = undefined;
      return;
    }
    throw err;
  }
}

/** Returns the active IANA display time zone, or `undefined` when automatic (browser time zone). */
export function getDisplayTimeZone(): string | undefined {
  return displayTimeZone;
}

/** Matches ISO-like date+time strings without any trailing timezone offset or `Z`. */
const ZONELESS_DATETIME_RE = /^\d{4}-\d{2}-\d{2}[ T]\d{2}:\d{2}(:\d{2}(\.\d+)?)?$/;

/**
 * Parses a server timestamp into a `Date`.
 * Zone-less `YYYY-MM-DD HH:MM[:SS[.fff]]` / `YYYY-MM-DDTHH:MM...` strings are treated as UTC.
 */
export function parseServerTime(value: string | number | Date | null | undefined): Date | null {
  if (value === null || value === undefined || value === '') return null;
  if (value instanceof Date) {
    return Number.isNaN(value.getTime()) ? null : value;
  }
  if (typeof value === 'number') {
    if (!Number.isFinite(value)) return null;
    const d = new Date(value);
    return Number.isNaN(d.getTime()) ? null : d;
  }
  const trimmed = value.trim();
  if (!trimmed) return null;
  const normalized = ZONELESS_DATETIME_RE.test(trimmed)
    ? `${trimmed.replace(' ', 'T')}Z`
    : trimmed;
  const d = new Date(normalized);
  return Number.isNaN(d.getTime()) ? null : d;
}

/** Formats an instant as short date + 2-digit hour/minute in the display time zone. */
export function formatDateTime(value: string | number | Date | null | undefined): string {
  if (value === null || value === undefined || value === '') return '-';
  const d = parseServerTime(value);
  if (!d) return typeof value === 'string' ? value : '-';
  return d.toLocaleString(undefined, {
    timeZone: getDisplayTimeZone(),
    year: 'numeric',
    month: 'short',
    day: 'numeric',
    hour: '2-digit',
    minute: '2-digit',
  });
}

/** Formats an instant as a short date in the display time zone. */
export function formatDate(value: string | number | Date | null | undefined): string {
  if (value === null || value === undefined || value === '') return '-';
  const d = parseServerTime(value);
  if (!d) return typeof value === 'string' ? value : '-';
  return d.toLocaleDateString(undefined, {
    timeZone: getDisplayTimeZone(),
    year: 'numeric',
    month: 'short',
    day: 'numeric',
  });
}

/** Formats an instant as hour/minute in the display time zone. */
export function formatTime(value: string | number | Date | null | undefined): string {
  if (value === null || value === undefined || value === '') return '';
  const d = parseServerTime(value);
  if (!d) return typeof value === 'string' ? value : '';
  return d.toLocaleTimeString(undefined, {
    timeZone: getDisplayTimeZone(),
    hour: '2-digit',
    minute: '2-digit',
  });
}

/** Formats an instant as a full locale timestamp (date + time with seconds) in the display time zone. */
export function formatTimestamp(value: string | number | Date | null | undefined): string {
  if (value === null || value === undefined || value === '') return '-';
  const d = parseServerTime(value);
  if (!d) return typeof value === 'string' ? value : '-';
  return d.toLocaleString(undefined, { timeZone: getDisplayTimeZone() });
}

/**
 * Returns the display time zone's offset from UTC in minutes (east positive),
 * or the browser's offset when no display time zone is set.
 */
export function displayUtcOffsetMinutes(at: Date = new Date()): number {
  const timeZone = getDisplayTimeZone();
  if (!timeZone) {
    return -at.getTimezoneOffset() || 0;
  }
  const parts = new Intl.DateTimeFormat('en-US', {
    timeZone,
    timeZoneName: 'longOffset',
  }).formatToParts(at);
  const tzPart = parts.find((p) => p.type === 'timeZoneName')?.value ?? '';
  if (tzPart === 'GMT' || tzPart === 'UTC') return 0;
  const match = /^GMT([+-])(\d{1,2}):(\d{2})$/.exec(tzPart);
  if (match) {
    const sign = match[1] === '-' ? -1 : 1;
    return sign * (Number(match[2]) * 60 + Number(match[3]));
  }
  return -at.getTimezoneOffset() || 0;
}

/** Returns the `YYYY-MM-DD` key of the instant in the display time zone. */
export function zonedDayKey(value: string | number | Date | null | undefined): string {
  const d = parseServerTime(value);
  if (!d) return '';
  return new Intl.DateTimeFormat('en-CA', {
    timeZone: getDisplayTimeZone(),
    year: 'numeric',
    month: '2-digit',
    day: '2-digit',
  }).format(d);
}
