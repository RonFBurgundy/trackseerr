import { getServerLinks, type ServerLinkEntity } from '@/services/libraryService';

export type OpenInToast = (message: string, tone?: 'ok' | 'error') => void;

/**
 * Open a song or album on the user's (first) media server from a row menu.
 * The tab is opened before the lookup because phones block tabs opened after an await.
 */
export async function openInMediaServer(entity: ServerLinkEntity, id: string, onToast: OpenInToast): Promise<void> {
  const tab = window.open('', '_blank');
  if (tab) tab.opener = null;
  try {
    const links = await getServerLinks(entity, id);
    if (links.length === 0) {
      tab?.close();
      onToast('Not found on your media servers', 'error');
      return;
    }
    const first = links[0];
    if (tab) tab.location.href = first.url;
    else window.location.assign(first.url);
    if (links.length > 1) onToast(`Opened in ${first.server_name}`);
  } catch (err: unknown) {
    console.warn('Could not look up media server links', err);
    tab?.close();
    onToast("Couldn't reach your media servers", 'error');
  }
}
