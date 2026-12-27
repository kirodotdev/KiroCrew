/**
 * What the app's own chat is doing (`@kirocrew/app-sdk`), for a page or a desktop window
 * that shows it as something other than the chat: a badge, a status line, a pet.
 *
 * It reads the dashboard's live session list, which the gateway sends whole on every
 * connect, so a page that opens in the middle of a turn is right with the first list. The
 * app names the chat, and gets a state only for one its manifest's `permissions.chatLaunch`
 * lets it create, held as the gateway holds the create (`dashboard/app_chat_launch.py`).
 * Every other key reads `'idle'`, as a chat that is not there or that this person may not see.
 */
import { useQuery } from '@tanstack/react-query'
import { useContext } from 'react'
import { api } from '../api/client'
import { queryClient as dashboardQueryClient } from '../api/queryClient'
import { knownChatLaunch, type ChatLaunchDeclaration } from '../components/appstore/chatLaunch'
import { useAppSelector } from '../store'
import { slotRowByKey } from '../store/slotIndex'
import type { ChatSlot } from '../types'
import { AppSdkContext } from './scopedApi'

/** `'approval'`: a tool waits for the person's approval. `'question'`: the chat waits for
 *  another answer of theirs. `'failed'`: the last turn ended without a reply. */
export type ChatActivity = 'idle' | 'running' | 'approval' | 'question' | 'failed'

interface AppRow {
  name?: string
  enabled?: boolean
  manifest?: { permissions?: object }
}

// The app list carries each manifest as it was written, so what the gateway reads as no
// declaration (`apps/chat_launch.py`) is none here too.
const KEY_PREFIX = /^[a-z0-9]+(?:-[a-z0-9]+)*-$/
const KEY_PREFIX_MAX = 64
/** What follows the prefix in a chat's key. */
const KEY_ID = /^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$/
/** The keys the gateway mints for chats of its own (`chat_launch.CORE_KEY_PREFIXES`). */
export const CORE_KEY_PREFIXES = ['chat-', 'cron-', 'workflow-', 'task-review-', 'member-'] as const

const overlap = (a: string, b: string): boolean => a.startsWith(b) || b.startsWith(a)

function declared(row: AppRow): ChatLaunchDeclaration | undefined {
  const launch = knownChatLaunch((row.manifest?.permissions as { chatLaunch?: unknown } | undefined)?.chatLaunch)
  if (!launch || launch.keyPrefix.length > KEY_PREFIX_MAX || !KEY_PREFIX.test(launch.keyPrefix)) return undefined
  if (CORE_KEY_PREFIXES.some(core => overlap(core, launch.keyPrefix))) return undefined
  return launch.ownKey && launch.keyPrefix !== `${row.name}-` ? undefined : launch
}

/** Whether *app* may create the chat *key*: it is on, declares the key, and no other
 *  installed app declares a prefix that overlaps. */
export function mayLaunchChat(apps: readonly AppRow[], app: string, key: string): boolean {
  const own = apps.find(row => row.name === app)
  const launch = own && own.enabled !== false ? declared(own) : undefined
  if (!launch) return false
  const prefix = launch.keyPrefix
  const covered = (launch.ownKey === true && key === prefix.slice(0, -1))
    || (key.startsWith(prefix) && KEY_ID.test(key.slice(prefix.length)))
  return covered && !apps.some(row => {
    const other = row === own ? undefined : declared(row)?.keyPrefix
    return other !== undefined && overlap(other, prefix)
  })
}

function activityOf(slot: ChatSlot | undefined): ChatActivity {
  // Held by an app or another mode, it is not the person's chat the app may launch.
  if (!slot || slot.app || slot.mode) return 'idle'
  if (slot.pending_approval) return 'approval'
  if (slot.needs_input || slot.needs_full_chat) return 'question'
  if (slot.running) return 'running'
  return slot.interrupted ? 'failed' : 'idle'
}

/** The state of the chat *slotKey*, kept current while the page is mounted. */
export function useChatActivity(slotKey: string): ChatActivity {
  const app = useContext(AppSdkContext)?.info.name
  const { data: own = false } = useQuery({
    // The dashboard's shared app list, which it reads again when an app is turned on or off.
    queryKey: ['apps'],
    queryFn: () => api.listApps(),
    staleTime: Infinity,
    enabled: app !== undefined,
    select: (apps: unknown) => app !== undefined && Array.isArray(apps) && mayLaunchChat(apps, app, slotKey),
  }, dashboardQueryClient)
  return useAppSelector(state => (own ? activityOf(slotRowByKey(state.dashboard.slots, slotKey)) : 'idle'))
}
