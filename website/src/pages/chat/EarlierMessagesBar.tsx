import { type ReactNode, useLayoutEffect, useRef } from 'react'

import ErrorNotice from '../../components/ErrorNotice'
import { Btn } from '../../components/ui'
import { i18nT } from '../../i18n/t'

/**
 * Top-of-transcript marker shown whenever the server reported unloaded history.
 *
 * It signals that older messages exist and gives an explicit control to anyone
 * whose scroll method the automatic trigger cannot observe. The chat page puts
 * its older-messages spinner here (`spinner`) while no pinned card is shown,
 * beside the button and no taller than it, so it never moves the list.
 */
export default function EarlierMessagesBar({ loading, failed, onLoad, onFocusRelease, handOff = true, spinner, newer = false }: {
  loading: boolean
  failed: boolean
  onLoad: () => void
  /** The page's older-messages spinner (`OlderMessagesSpinner`), when it lives here. */
  spinner?: ReactNode
  /** Called on unmount only while this control still holds focus. */
  onFocusRelease?: () => void
  /** Offer the failure's ask-the-agent hand-off. On by default (the page's
   *  contract); a host whose composer draft is unsaved local state that the
   *  hand-off's navigation would discard (the app embed) turns it off. */
  handOff?: boolean
  /** It stands for the rows below (`NewerMessagesBar`). */
  newer?: boolean
}) {
  const btnRef = useRef<HTMLButtonElement | null>(null)
  const releaseRef = useRef(onFocusRelease)
  useLayoutEffect(() => { releaseRef.current = onFocusRelease })
  // The last page unmounts this bar, so whoever just activated it would land on
  // <body>: hand focus to the transcript rather than drop it.
  useLayoutEffect(() => () => {
    const btn = btnRef.current
    if (btn && document.activeElement === btn) releaseRef.current?.()
  }, [])

  const label = failed
    ? i18nT('pages.chat.earlierMessagesBar.retry')
    : i18nT('pages.chat.earlierMessagesBar.load_earlier_messages')

  return (
    <div className="flex flex-wrap justify-center items-center gap-2 px-4 py-2 mx-auto w-full" style={{ maxWidth: 'var(--mc-content-width, 900px)' }}>
      {/* The rejected history-page read goes through the shared notice; the Btn
          stays the retry. Hand-off on: this bar holds no draft, the host
          composer's draft is persisted per slot, and an in-chat hand-off opens a
          fresh slot without navigating away. */}
      {failed && (
        <ErrorNotice variant="inline" message={newer ? i18nT('pages.chat.earlierMessagesBar.load_newer_failed') : i18nT('pages.chat.earlierMessagesBar.load_failed')} askAgent={handOff} />
      )}
      {spinner}
      <Btn
        ref={btnRef}
        type="button"
        data-testid={newer ? 'load-newer-messages' : 'load-earlier-messages'}
        onClick={() => { if (!loading) onLoad() }}
        // aria-disabled, not disabled: a disabled button drops focus to <body>, and
        // this control exists for the keyboard and AT users that would strand.
        aria-disabled={loading}
        aria-busy={loading}
        className={[
          'text-[13px] leading-5 text-muted',
          loading ? 'opacity-50' : '',
        ].join(' ')}
      >
        {label}
      </Btn>
    </div>
  )
}
