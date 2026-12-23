/** Binds a chat opened from what someone shared to the shared folder's runner. */
import type { QueryClient } from '@tanstack/react-query'
import { api, type ConnectedServerFolder } from '../../api/client'
import { expectSlotEnvironment, publishSlotEnvironment, slotEnvironmentQueryKey } from '../../components/sessionEnvironmentHooks'

export const foldersKey = (serverId: string) => ['connected-servers', serverId, 'folders'] as const

/** A folder's lease is on its runner in these states (`folder_choices.PLACED_LEASE_STATES`). */
const PLACED = ['active', 'held']

/** Bind the new chat, already on screen, to the folder. Its chip names the folder's
 *  pool and runner as the sidebar lists them until the gateway answers. */
export async function placeSharedChat(queryClient: QueryClient, slot: string, serverId: string, folderId: string, session?: string) {
  // The folder's picker id, as the server's environment rows name it.
  const profile = `${serverId}_${folderId}`
  const folder = queryClient.getQueryData<{ folders: ConnectedServerFolder[] }>(foldersKey(serverId))?.folders.find(f => f.id === folderId)
  if (folder?.pool_name) {
    const runner = PLACED.includes(folder.lease_state ?? '') ? folder.runner_name ?? '' : ''
    await expectSlotEnvironment(queryClient, slot, { profile, provider: 'connected_server_folder', runs_on: { pool: folder.pool_name, runner, server: '' } })
  }
  try {
    await publishSlotEnvironment(queryClient, slot, await api.setChatSlotEnvironment(slot, profile, session))
  } catch (error) {
    // Not bound: the chat stays on this machine, so read that back.
    void queryClient.resetQueries({ queryKey: slotEnvironmentQueryKey(slot) })
    throw error
  }
}
