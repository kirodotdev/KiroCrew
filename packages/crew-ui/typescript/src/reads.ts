import { useCallback } from 'react';
import {
  getGrant,
  listBots,
  listConversationItems,
  unwrap,
  type Bot,
  type ConversationItem,
  type GrantSelf,
} from '@aws/kiro-crew';

import { useCrew } from './CrewProvider.js';
import { connectionProblem, type ConnectionProblem } from './connection.js';
import { allPages } from './pages.js';
import { bounded } from './retry.js';
import { useLoad, type Loaded } from './useLoad.js';

/** The Bots the app's grant may use, with their status (`GET /v1/crew/bots`). */
export function useBots(): Loaded<Bot[]> {
  const crew = useCrew();
  const load = useCallback(
    (signal: AbortSignal) =>
      allPages((after) => bounded(signal, async (signal) =>
        unwrap(await listBots({ client: crew.client, query: { after }, signal })),
      )),
    [crew],
  );
  return useLoad(load);
}

export interface GrantState extends Loaded<GrantSelf> {
  /** Why the app cannot use the Kiro Crew now, from the grant's status or the read's error. */
  problem: ConnectionProblem | undefined;
}

/**
 * The app's own grant (`GET /v1/crew/grant`). It still answers while the grant is
 * paused, so the app can say why it stopped.
 */
export function useGrant(): GrantState {
  const crew = useCrew();
  const load = useCallback(
    (signal: AbortSignal) => bounded(signal, async (signal) => unwrap(await getGrant({ client: crew.client, signal }))),
    [crew],
  );
  const loaded = useLoad(load);
  // A revoked grant cannot read itself: that read is refused 401 token_revoked.
  const fromStatus: ConnectionProblem | undefined = loaded.data?.status === 'paused' ? 'paused' : undefined;
  return { ...loaded, problem: connectionProblem(loaded.error) ?? (loaded.error ? undefined : fromStatus) };
}

/** Every item of one conversation, oldest first (`GET /v1/conversations/{id}/items`). */
export function useConversationItems(conversationId: string): Loaded<ConversationItem[]> {
  const crew = useCrew();
  const load = useCallback(
    (signal: AbortSignal) =>
      allPages((after) => bounded(signal, async (signal) =>
        unwrap(
          await listConversationItems({
            client: crew.client,
            path: { conversation_id: conversationId },
            query: { after, order: 'asc' },
            signal,
          }),
        ),
      )),
    [crew, conversationId],
  );
  return useLoad(load);
}
