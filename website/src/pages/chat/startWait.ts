/**
 * What a chat's start waits for: the `start_wait` a gateway with shared engines puts on
 * the chat's slot row while the wait lasts. Absent from any other gateway, and a kind this
 * build has no words for reads as no wait, so the row keeps the text it had.
 */
import type { EnvironmentStart } from '../../components/sessionEnvironmentHooks'
import { i18nT } from '../../i18n/t'

/** The label for *kind*, or `null` for none. */
export function startWaitText(kind: string | undefined): string | null {
  switch (kind) {
    case 'slot': return i18nT('pages.chatSidebar.start_wait_slot')
    case 'memory': return i18nT('pages.chatSidebar.waiting_for_memory')
    case 'rate_limit': return i18nT('pages.chatSidebar.start_wait_rate_limit')
    case 'engine': return i18nT('pages.chatSidebar.start_wait_engine')
    case 'seat': return i18nT('pages.chatSidebar.start_wait_seat')
    default: return null
  }
}

/**
 * The wait a RUNNING chat shows in place of "Thinking…", on its row and in the open chat.
 * Never `seat`: those are the starts a conductor dispatched, waiting on their own while its
 * turn works (it reviews and closes the workers they wait for), so the turn's status stays.
 */
export function startWaitStatus(slot: { running?: boolean; start_wait?: string } | null | undefined): EnvironmentStart | null {
  const text = slot?.running && slot.start_wait !== 'seat' ? startWaitText(slot.start_wait) : null
  return text === null ? null : { label: text, stage: text, elapsed: '', steps: [] }
}
