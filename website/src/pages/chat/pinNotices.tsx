/** A chat's pin notices and their words, shared by the Sessions chat
 *  (`page/ChatPaneNotices.tsx`) and a Bot's chat (`components/ChatPane.tsx`). */
import { X } from 'lucide-react'

import ErrorNotice from '../../components/ErrorNotice'
import { i18nT } from '../../i18n/t'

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
 *  status line. The Sessions chat and a Bot's chat both draw this. */
export function PinNotices({ pinError, pinStatus, onDismiss }: { pinError: string | null; pinStatus: string | null; onDismiss: () => void }) {
  return (
    <>
      <ErrorNotice
        message={pinError}
        onDismiss={onDismiss}
        askAgent
        className="mx-4 mt-2 mb-0 animate-rise"
        testId="pin-error"
      />
      {pinStatus && (
        <div role="status" className="mx-4 mt-2 mb-0 bg-bg-elevated border rounded-lg pl-rail-offset-3 pr-rail-offset-3 py-3 flex items-center gap-3 animate-rise" style={{ borderColor: 'color-mix(in srgb, var(--warn) 45%, transparent)' }}>
          <span className="text-sm text-text flex-1">{pinStatus}</span>
          <button onClick={onDismiss} aria-label={i18nT('app.dismiss')} className="text-muted hover:text-text leading-none p-0.5"><X className="w-4 h-4" /></button>
        </div>
      )}
    </>
  )
}
