import { useEffect, useLayoutEffect, useMemo, useReducer, useRef, useState } from 'react'
import { useAppSelector, useAppStore } from '../../../store'
import { PENDING_OPEN_LEASE_MS, selectNewChatOpening, selectOpeningSession } from '../../../store/chatSlice'
import { ChatTranscriptSkeleton } from '../../../components/ChatTranscriptSkeleton'
import { COMPOSER_RADIUS } from '../../../components/composerRadius'
import { INPUT_TYPO } from '../../../components/PasteHighlightLayer'
import Glass from '../../../components/Glass'
import { i18nT } from '../../../i18n/t'
import { restoreToComposer } from '../../../utils/composerRestore'
import { activeElementIsEditable } from '../../../utils/editableTarget'
import { isTouchDevice } from '../../../utils/isTouchDevice'
import { linkSlotKey } from '../../../utils/sessionKeys'
import { focusComposerElement, queryComposer } from '../composerFocus'
import { topDownDockTop } from '../composerDockMetrics'

/** How long after its last key an unfinished word in the box holds the opened session back.
 *  A phone keyboard composes every word and leaves the last one open, so its end alone may
 *  never come; somebody who picks from an input method's list needs a moment without a key. */
export const WORD_REST_MS = 2_000

export interface OpeningSession {
  /** The transcript key the pick named. */
  key: string
  title: string
  startedAt: number
  /** The cover's message box says whether an input method is spelling a word in it. */
  onComposing: (composing: boolean) => void
}

/**
 * The closed session the user just picked, from the click until it opens, is refused, or
 * the user picks another chat, the one being left included. However long the answer takes,
 * the pane keeps its title: it opens there when it comes, never over a chat given back.
 * It also stays until a word an input method is spelling in its box is in, or has rested for
 * `WORD_REST_MS`: the box that takes over would cut it.
 */
export function useOpeningSession(): OpeningSession | null {
  const opening = useAppSelector(selectOpeningSession)
  const [composing, onComposing] = useState(false)
  const shown = useRef(opening)
  if (opening || !composing) shown.current = opening
  const session = shown.current
  return useMemo(() => session && { key: session.key, title: session.title, startedAt: session.startedAt, onComposing }, [session])
}

/** Whether the new chat the person asked for is on its way (`selectNewChatOpening`). No write to
 *  the store marks the moment its request counts as hung, so a timer draws the page again then. */
export function useNewChatOpening(): boolean {
  const opening = useAppSelector(s => selectNewChatOpening(s))
  const startedAt = useAppSelector(s => s.chat.foregroundCreateOrigin?.startedAt)
  const [drawn, redraw] = useReducer((n: number) => n + 1, 0)
  useEffect(() => {
    if (!opening || !startedAt) return
    const hung = setTimeout(redraw, startedAt + PENDING_OPEN_LEASE_MS - Date.now())
    return () => clearTimeout(hung)
  }, [opening, startedAt, drawn])
  return opening
}

/** Spread on what belongs to the chat being left while a closed session *opening* shows
 *  under its own title: no pointer, key or tap reaches it, so nothing there renames,
 *  closes, stops or answers a chat the page no longer names. */
export const heldWhile = (opening: boolean): { inert?: '' } => (opening ? { inert: '' } : {})

/** Class of a control `heldWhile` holds: faint while it is, as every icon button that is off. */
export const heldLook = (opening: boolean): string => (opening ? 'transition-opacity opacity-30' : 'transition-opacity')

/** Class of the box around the composer dock. While a closed session *opening* shows, all
 *  the dock draws belongs to the chat being left (its draft, chips, cards and queue), so
 *  none of it does. It stays mounted, so the draft is there when that chat is back. */
export const dockWhile = (opening: boolean): string => (opening ? 'contents invisible' : 'contents')

/** The slot key of the session whose transcript key is *key*, whether it is open or not. */
const slotOfSession = (slots: ReadonlyArray<{ key: string; history_key?: string }>, key: string): string =>
  slots.find(s => s.history_key && linkSlotKey(s.history_key) === linkSlotKey(key))?.key ?? linkSlotKey(key)

/**
 * The opening session's message box. What is typed or pasted here becomes that session's
 * draft: its own box holds it once it opens, now or at a later pick. Nothing is sent from
 * here. The caret comes here as it goes to the message box of any chat a click opens, and
 * leaves for the message box the pane shows next.
 */
function OpeningMessageBox({ session: { key, onComposing } }: { session: OpeningSession }) {
  const store = useAppStore()
  const box = useRef<HTMLTextAreaElement>(null)
  const rest = useRef<ReturnType<typeof setTimeout>>()
  const spelling = (on: boolean) => {
    clearTimeout(rest.current)
    if (on) rest.current = setTimeout(() => onComposing(false), WORD_REST_MS)
    onComposing(on)
  }
  useLayoutEffect(() => {
    const el = box.current!
    const fromHeldBox = document.activeElement?.matches('[inert] [data-composer-input]')
    if (fromHeldBox || !(isTouchDevice() || activeElementIsEditable())) el.focus({ preventScroll: true })
    // A reload unmounts nothing. The box is emptied with it, so no text is handed over twice.
    const handOver = () => {
      if (el.value) restoreToComposer(slotOfSession(store.getState().dashboard.slots, key), el.value)
      el.value = ''
    }
    // Ahead of the message box's own save at pagehide, which has to find the text. A page
    // the browser keeps for the way back keeps this box as it is.
    const leave = (e: PageTransitionEvent) => { if (!e.persisted) handOver() }
    window.addEventListener('pagehide', leave, true)
    return () => {
      window.removeEventListener('pagehide', leave, true)
      clearTimeout(rest.current)
      onComposing(false)
      handOver()
      if (document.activeElement !== el) return
      // Once this commit has drawn the next message box, unless something took the caret.
      queueMicrotask(() => {
        const next = activeElementIsEditable() ? null : queryComposer()
        if (next) focusComposerElement(next)
      })
    }
  }, [key, onComposing, store])
  return (
    <textarea
      ref={box}
      dir="auto"
      aria-label={i18nT('components.chatInput.message_input')}
      data-composer-input=""
      onCompositionStart={() => spelling(true)}
      onCompositionUpdate={() => spelling(true)}
      onCompositionEnd={() => spelling(false)}
      onBlur={() => spelling(false)}
      // The clear border and the space under the text are the frame and the row of buttons
      // the session's own box has, so the text stays where it is as that one takes over.
      className={/* focus-cue-ok: the composer's own rule -- its glass does not change on focus; the caret is the indicator. */ `block w-full [--composer-pb:3rem] [field-sizing:content] min-h-[88px] max-h-[50vh] resize-none border border-transparent [scrollbar-gutter:stable] bg-transparent text-text outline-hidden ${INPUT_TYPO}`}
    />
  )
}

/**
 * Drawn over the pane while a closed session opens, under the title the header already took
 * from it: the skeleton every open shows, and the session's message box, without the buttons
 * it has once the session is there. It sits over the turn rail beside the rows, and under
 * the header and the sessions drawer. *gutter* is the scrollbar's column the dock leaves free.
 * With *topDown* the dock sits at *dockTop* under the title band, so the box sits there too.
 */
export function OpeningSessionCover({ session, gutter = 0, topDown = false, dockTop = 0 }: { session: OpeningSession; gutter?: number; topDown?: boolean; dockTop?: number }) {
  return (
    <div className="absolute inset-0 z-[4] cursor-progress" data-testid="session-opening">
      <div aria-busy="true"><ChatTranscriptSkeleton /></div>
      {/* The composer's own column, box and context row, so the box stays where it is as the session opens. */}
      <div className={topDown ? 'absolute left-0 z-[3]' : 'absolute left-0 bottom-0 z-[3]'} style={topDown ? { right: gutter, top: topDownDockTop(dockTop) } : { right: gutter }} data-testid="session-opening-box">
        <div className={topDown ? 'mx-auto w-full px-4 pt-1' : 'mx-auto w-full px-4 pb-9'} style={{ maxWidth: 'var(--mc-input-width, 900px)' }}>
          <Glass radius={COMPOSER_RADIUS} className="glass-shadow">
            <OpeningMessageBox session={session} />
          </Glass>
        </div>
      </div>
    </div>
  )
}
