import { useQuery, type QueryClient } from '@tanstack/react-query'

import { api } from '../../api/client'
import { useViewerIsNotOwner } from './useSharedCrew'
import { sharedCrewKeys } from './sharedCrewSocket'

/**
 * Whether the gateway keeps *action* for the Crew's owner and this tab is not
 * the owner's. The names and the answer are the gateway's (`OWNER_RULES`, sent
 * by `/api/auth/me`), so a control never carries its own copy of the rule.
 *
 * `false` for the owner's own tab, which never asks for the list, and on a
 * gateway too old to say who the viewer is. Otherwise the action is held until
 * an answer allows it: while the gateway has not said who the viewer is, or
 * failed to, and for a teammate until the list leaves the action out. The app
 * shell reads the same answer on boot, so an owner opening a page has it.
 * `client` names the cache for a caller that may render outside the provider.
 * Not `enabled`, it asks nothing and holds nothing: there is nothing to hold.
 */
export function useOwnerOnlyAction(action: string, client?: QueryClient, enabled = true): boolean {
  const { notOwner, owner, unsaid } = useViewerIsNotOwner(client, enabled)
  const { data } = useQuery({
    queryKey: [...sharedCrewKeys.viewer, 'owner-only-actions'],
    queryFn: () => api.viewerOwnerOnlyActions(),
    enabled: enabled && notOwner,
    staleTime: 60_000,
    retry: false,
  }, client)
  if (!enabled || owner || unsaid) return false
  return !notOwner || (data?.includes(action) ?? true)
}
