/** A chat's pin notices and their words, shared by the Sessions chat
 *  (`page/ChatPaneNotices.tsx`) and a Bot's chat (`components/ChatPane.tsx`). */
import { X } from 'lucide-react'

import ErrorNotice from '../../components/ErrorNotice'
import { Btn } from '../../components/ui'
import { i18nT } from '../../i18n/t'
import { useLanguageGeneration } from '../../i18n/useLanguageGeneration'

/** The words for `useChatPins`' `error`, split by kind: `pinError` is a pin or
 *  unpin request that FAILED, `pinStatus` an answer (the pin limit is reached). */
export function pinNoticeText(error: 'pin' | 'pin_limit' | 'unpin' | null): { pinError: string | null; pinStatus: string | null } {
  return {
    pinError: error && error !== 'pin_limit'
      ? i18nT(error === 'pin' ? 'pages.chat.pins.pin_failed' : 'pages.chat.pins.unpin_failed')
      : null,
    pinStatus: error === 'pin_limit' ? i18nT('pages.chat.pins.pin_limit_reached') : null,
  }
}

/** A chat's pin notices: the failure through ErrorNotice, the answer as a
 *  status line. The Sessions chat and a Bot's chat both draw this. `opaque`
 *  backs the failure's tint where the notice floats over transcript rows (a
 *  Bot's chat dock), as that dock's jump notice is backed. */
export function PinNotices({ pinError, pinStatus, onDismiss, opaque }: { pinError: string | null; pinStatus: string | null; onDismiss: () => void; opaque?: boolean }) {
  // Follows a language switch for the dismiss label (a compiled parent caches this child).
  useLanguageGeneration()
  const error = (
    <ErrorNotice
      message={pinError}
      onDismiss={onDismiss}
      askAgent
      className={opaque ? '' : 'mx-4 mt-2 mb-0 animate-rise'}
      testId="pin-error"
    />
  )
  return (
    <>
      {opaque ? pinError && <div className="mx-4 mt-2 mb-0 rounded-lg bg-bg-elevated animate-rise">{error}</div> : error}
      {pinStatus && (
        <div role="status" className="mx-4 mt-2 mb-0 bg-bg-elevated border rounded-lg pl-rail-offset-3 pr-rail-offset-3 py-3 flex items-center gap-3 animate-rise" style={{ borderColor: 'color-mix(in srgb, var(--warn) 45%, transparent)' }}>
          <span className="text-sm text-text flex-1">{pinStatus}</span>
          <Btn onClick={onDismiss} aria-label={i18nT('app.dismiss')} className="border-0 bg-transparent hover:bg-transparent rounded-none p-0.5 leading-none text-muted hover:text-text"><X className="w-4 h-4" /></Btn>
        </div>
      )}
    </>
  )
}
