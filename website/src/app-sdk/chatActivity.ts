/**
 * What the app's own chat is doing (`@kirocrew/app-sdk`), for a page or a desktop window
 * that shows it as something other than the chat: a badge, a status line, a pet.
 *
 * It is the state the dashboard's session list shows for the chat (`inferLane` with the
 * list's own signals), read from the store the gateway fills on every connect, so a page
 * that opens in the middle of a turn is right with the first list. The app names the chat,
 * and gets a state only for one its manifest's `permissions.chatLaunch` covers. Every other
 * key reads `'idle'`, as a chat that is not there or that this person may not see.
 */
import { useQuery } from '@tanstack/react-query'
import { useContext } from 'react'
import { api } from '../api/client'
import { queryClient as dashboardQueryClient } from '../api/queryClient'
import { useAppSelector } from '../store'
import { coversChat, selectChatActivity } from './chatActivityState'
import { AppSdkContext } from './scopedApi'

/** `'approval'`: a tool of the chat or of an agent it started waits for the person's approval.
 *  `'question'`: the chat waits for another answer or choice of theirs. `'failed'`: the last
 *  turn ended without a reply. */
export type ChatActivity = 'idle' | 'running' | 'approval' | 'question' | 'failed'

/** The state of the chat *slotKey*, kept current while the page is mounted. */
export function useChatActivity(slotKey: string): ChatActivity {
  const app = useContext(AppSdkContext)?.info.name
  const { data: covered = false } = useQuery({
    // The dashboard's shared app list, which it reads again when an app is turned on or off.
    queryKey: ['apps'],
    queryFn: () => api.listApps(),
    staleTime: Infinity,
    enabled: app !== undefined,
    select: (apps: unknown) => app !== undefined && Array.isArray(apps) && coversChat(apps, app, slotKey),
  }, dashboardQueryClient)
  return useAppSelector(state => (covered ? selectChatActivity(state, slotKey) : 'idle'))
}
