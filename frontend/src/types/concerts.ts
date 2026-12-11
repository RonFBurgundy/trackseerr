import type { components } from './api';

export type ConcertShow = components['schemas']['ConcertShow'];
export type ConcertArtist = components['schemas']['ConcertArtist'];
export type ConcertShowList = components['schemas']['ConcertShowList'];

export interface ConcertSavedResult {
  event_id: string;
  saved: boolean;
}

/** Which artist's shows to load: by name (everyone) or by library id (admins). */
export type ArtistShowsTarget = { name: string } | { artistId: string | number };
