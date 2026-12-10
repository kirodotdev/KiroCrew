import { i18nT } from '../../i18n/t'
import { toolStatusLabel, type ToolStatusDetail } from '../../utils/toolStatusLabel'

/** A slot's running-status line. A compaction says the chat footer's word, whatever
 *  phase the status detail still holds. Every other phase resolves through
 *  toolStatusLabel: `thinking`/`streaming` map to catalog keys at render time, a
 *  server-supplied status (`kind: 'thinking'` with its own `label`) passes through,
 *  and a `tool` phase honors `simplifiedToolNames`, as the transcript's tool pill
 *  does. The generic copy covers whatever resolves to nothing (an early `idle`).
 *  Split out of `SessionRow.tsx` to keep that file under the line cap. */
export function slotStatusText(detail: ToolStatusDetail | undefined, compacting: boolean, simplifiedToolNames: boolean, uiLang: string, queued = false): string {
  // A turn still waiting in Shared Crew fair admission has not started.
  if (queued) return i18nT('sharedCrew.queued_send')
  return compacting ? i18nT('pages.chat.chatFooter.compacting') : toolStatusLabel(detail, simplifiedToolNames, uiLang) || i18nT('pages.chatSidebar.thinking')
}
