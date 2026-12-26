/**
 * Who tells the person, outside the app, how a desktop agent request went.
 *
 * Its panel does (`pages/desktop-agent/useRunNotice.ts`): one system notification for a
 * whole request, its helpers' included, in words that name nothing of it. So where the
 * panel can be, the general paths post none for its chat: the opt-in finished-chat toast
 * (`websocket/turnCompletion.ts`), which goes by one turn, and an approval's banner
 * (`websocket/chatStream.ts`, `useNativeNotification.ts`), whose words quote the call.
 */
import type { ChatSlot } from '../types'
import { PREVIEW_ASK_KIRO_CREW, readPreviewFlag } from '../utils/previewFlags'

/** Whether the panel tells how *slot* went: a desktop agent chat, in the Mac app that
 *  can show the panel, with its feature preview on. */
export function panelTells(slots: readonly Pick<ChatSlot, 'key' | 'origin'>[], slot: string | null | undefined): boolean {
  return Boolean(slot) && typeof window !== 'undefined' && window.desktopAgentAPI !== undefined && readPreviewFlag(PREVIEW_ASK_KIRO_CREW)
    && slots.some(row => row.key === slot && row.origin === 'desktop_agent')
}
