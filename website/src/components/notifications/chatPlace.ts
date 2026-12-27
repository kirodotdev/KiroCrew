/**
 * Where a chat named by its slot key is drawn, for every way out of a notification
 * (the detail panel's Go to chat and Resume chat, the bell inbox's Open chat): a
 * Bot's DM thread lives on the Members page and a chat an app hides from the
 * session lists on that app's page, not on /chat. `null` means /chat draws it.
 */
import { isMemberThreadSlot } from '../../hooks/unreadOnAttention'
import { appNavTarget } from '../../appNav'
import { isChatPageSurface, slotChannelNamespace } from '../../utils/channelOrigin'
import type { InstalledApp } from '../appstore/types'

/** The Members page that shows a note's mate thread, or null for a note from any
 *  other session. The chat page does not render a mate's DM thread, so both of the
 *  note's buttons open the page its sidebar row opens: the open slot's `agent`
 *  names the mate, and an open thread without one opens the bare Members page.
 *  Once the thread has closed, the note's `member` names the mate, and a note
 *  without one returns null so Resume chat resumes it from history. */
export function memberThreadPage(
  slotKey: string | undefined,
  openSlot: { agent?: string } | null | undefined,
  member: { name: string } | null,
  slots: ReadonlyArray<{ key: string; mode?: string }>,
): string | null {
  if (!slotKey || !isMemberThreadSlot(slotKey, slots)) return null
  const name = openSlot ? openSlot.agent : member?.name
  if (name) return `/members?member=${encodeURIComponent(name)}`
  return openSlot ? '/members' : null
}

/** The page of the app that keeps this open chat out of the session lists
 *  (`permissions.hiddenSessions`), or null. /chat does not list such a chat, so
 *  "Go to chat" opens the app's page, where it lives. */
export function hiddenChatAppPage(
  openSlot: { mode?: string; surface?: string } | null | undefined,
  apps: readonly InstalledApp[] | undefined,
): string | null {
  // `surface` is "" while the app may not hide the chat: it is listed on /chat.
  const mode = openSlot?.surface ?? openSlot?.mode
  if (!mode || isChatPageSurface(mode)) return null
  const app = apps?.find(a => a.name === mode && a.manifest?.permissions?.hiddenSessions === true)
  return app ? appNavTarget(app)?.route ?? null : null
}

/** What reopens the closed chat a note names: its tab, its transcript, and no
 *  title, since the note's own is not the chat's. An app writes its note's fields
 *  itself, so the transcript it names opens under its own name, never as another
 *  tab. A note stored without `history_key` gets the key its tab's name implies: a
 *  channel tab is named after its transcript, a job's tab `cron-<job id>` runs on
 *  `cron:<job id>` (the gateway's `slot_transcript_key`), any other chat's
 *  transcript is `dashboard:<slot>`.
 *  shortcut: a Task Runner result or one run's own cron tab cannot be told by its
 *  name, so such an older note still opens empty. */
export function noteResumeTarget(slot: string, note: { history_key?: string; source?: string }): { key: string; slot: string; title: string } {
  const named = note.history_key
  if (named) return { key: named, slot: note.source?.startsWith('app:') ? named : slot, title: '' }
  if (slotChannelNamespace(slot)) return { key: slot, slot, title: '' }
  const isJobTab = /^cron-[0-9a-f]{8}$/.test(slot)
  return { key: isJobTab ? slot.replace('cron-', 'cron:') : `dashboard:${slot}`, slot, title: '' }
}
