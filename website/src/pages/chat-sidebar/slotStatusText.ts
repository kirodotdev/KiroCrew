import { i18nT } from '../../i18n/t'
import { toolStatusLabel, type ToolStatusDetail } from '../../utils/toolStatusLabel'
import { startWaitStatus } from '../chat/startWait'

/** What the turn of a RUNNING chat still waits for before it starts: a place in Shared Crew's
 *  fair admission, or its own start. `null` once it has started, and for an idle chat. */
export function queuedStatusText(slot: { running?: boolean; admission_queued?: boolean; start_wait?: string }): string | null {
  if (!slot.running) return null
  return slot.admission_queued ? i18nT('sharedCrew.queued_send') : startWaitStatus(slot)?.label ?? null
}

/** A slot's running-status line. A compaction says the chat footer's word, whatever
 *  phase the status detail still holds. Every other phase resolves through
 *  toolStatusLabel: `thinking`/`streaming` map to catalog keys at render time, a
 *  server-supplied status (`kind: 'thinking'` with its own `label`) passes through,
 *  and a `tool` phase honors `simplifiedToolNames`, as the transcript's tool pill
 *  does. The generic copy covers whatever resolves to nothing (an early `idle`).
 *  Split out of `SessionRow.tsx` to keep that file under the line cap. */
export function slotStatusText(detail: ToolStatusDetail | undefined, compacting: boolean, simplifiedToolNames: boolean, uiLang: string, queued: string | null = null): string {
  // A turn that still waits has not started (`queuedStatusText`).
  if (queued) return queued
  return compacting ? i18nT('pages.chat.chatFooter.compacting') : toolStatusLabel(detail, simplifiedToolNames, uiLang) || i18nT('pages.chatSidebar.thinking')
}
