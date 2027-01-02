import { useState } from 'react'
import { Clock } from 'lucide-react'

import { Btn } from '../../../components/ui'
import ErrorNotice from '../../../components/ErrorNotice'
import { browserLiveStore } from '../../../hooks/useBrowserLive'
import { i18nT } from '../../../i18n/t'
import { useLanguageGeneration } from '../../../i18n/useLanguageGeneration'
import { askKindName } from './askKindName'
import type { QuickAskLapsed } from './types'

/**
 * Under the card once an ask ran out: one press has the agent ask again, with
 * nothing to write. The gateway drops the row (its event) once that turn starts.
 */
export function QuickAskLapsedRow({ lapsed, sessionKey }: { lapsed: QuickAskLapsed; sessionKey: string }) {
  useLanguageGeneration()
  const [busy, setBusy] = useState(false)
  const [failed, setFailed] = useState<'' | 'limit' | 'send'>('')
  // A step's own card ("js", "upload") asked for an approval.
  const what = askKindName(lapsed.kind) ?? i18nT('pages.chat.quickAsk.replay_kind_confirm')
  const askAgain = async () => {
    setBusy(true)
    setFailed('')
    const r = await browserLiveStore.answerAsk(sessionKey, lapsed.id, 'reopen')
    setBusy(false)
    setFailed(r.ok ? '' : r.error === 'usage_limit' ? 'limit' : 'send')
  }
  return (
    <div className="flex flex-wrap items-center gap-2 border-t border-border px-3 py-2" data-testid="quick-ask-lapsed">
      <Clock size={14} aria-hidden="true" className="shrink-0 text-muted" />
      <span className="min-w-0 flex-1 text-[13px] text-text">{i18nT('pages.chat.quickAsk.ran_out', { what })}</span>
      <Btn type="button" onClick={() => { void askAgain() }} disabled={busy} data-testid="quick-ask-again">{i18nT('pages.chat.quickAsk.ask_again')}</Btn>
      {failed === 'limit' ? (
        <ErrorNotice variant="inline" message={i18nT('pages.chat.quickAsk.limit_reached')} className="basis-full" noHandoffReason="the usage limit that keeps this chat's turn from starting keeps an Ask-the-agent chat's from starting too, until it resets" testId="quick-ask-again-error" />
      ) : (
        <ErrorNotice variant="inline" message={failed ? i18nT('pages.chat.quickAsk.error_send_failed') : ''} className="basis-full" askAgent testId="quick-ask-again-error" />
      )}
    </div>
  )
}
