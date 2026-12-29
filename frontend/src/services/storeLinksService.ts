import { apiRequest } from './apiClient';
import type { Schema } from '@/types/apiSchema';
import type { StoreLinkItem } from '@/types/models';

export interface GetStoreLinksParams {
  releaseGroupMbid?: string | null;
  artistMbid?: string | null;
  artist?: string | null;
  album?: string | null;
}

export async function getStoreLinks(params: GetStoreLinksParams): Promise<StoreLinkItem[]> {
  const query = new URLSearchParams();
  if (params.releaseGroupMbid) query.set('release_group_mbid', params.releaseGroupMbid);
  if (params.artistMbid) query.set('artist_mbid', params.artistMbid);
  if (params.artist) query.set('artist', params.artist);
  if (params.album) query.set('album', params.album);
  const qs = query.toString();
  const res = await apiRequest<Schema<'StoreLinksResponse'>>(
    qs ? `/api/store-links?${qs}` : '/api/store-links'
  );
  return res?.links ?? [];
}

const RELEASE_GROUP_ID = /^musicbrainz:release-group:([0-9a-f-]{36})$/i;

/** The MusicBrainz release-group id inside a discovery album id (`musicbrainz:release-group:<uuid>`), else null. */
export function releaseGroupMbidFromDiscoveryId(discoveryId: string | null | undefined): string | null {
  const match = discoveryId ? RELEASE_GROUP_ID.exec(discoveryId) : null;
  return match ? match[1] : null;
}
