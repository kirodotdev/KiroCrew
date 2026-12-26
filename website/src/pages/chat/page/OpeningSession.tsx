import { useEffect, useLayoutEffect, useRef, useState } from 'react'
import { useAppSelector } from '../../../store'
import { PENDING_OPEN_LEASE_MS, selectOpeningSession } from '../../../store/chatSlice'
import { ChatTranscriptSkeleton } from '../../../components/ChatTranscriptSkeleton'

/**
 * The closed session the user just picked, from the click until it opens, is refused, or
 * the user picks another. A request that never answers stops counting after
 * `PENDING_OPEN_LEASE_MS`, which gives the open chat its pane back.
 */
export function useOpeningSession(): { title: string; startedAt: number } | null {
  const opening = useAppSelector(selectOpeningSession)
  const startedAt = opening?.startedAt
  const [lapsed, setLapsed] = useState<number | null>(null)
  useEffect(() => {
    if (startedAt === undefined) return
    const lease = setTimeout(() => setLapsed(startedAt), Math.max(0, startedAt + PENDING_OPEN_LEASE_MS - Date.now()))
    return () => clearTimeout(lease)
  }, [startedAt])
  const shown = opening && opening.startedAt !== lapsed ? opening : null
  useCaretBack(!!shown)
  return shown
}

/** Spread on what belongs to the chat being left while a closed session *opening* shows
 *  under its own title: no pointer, key or tap reaches it, so nothing there renames,
 *  closes, stops or answers a chat the page no longer names. */
export const heldWhile = (opening: boolean): { inert?: '' } => (opening ? { inert: '' } : {})

/** A held pane drops the caret from its message box. Give it back once the pane is the
 *  user's again, unless they put it somewhere else meanwhile. */
function useCaretBack(opening: boolean): void {
  const box = useRef<HTMLElement | null>(null)
  useLayoutEffect(() => {
    const at = document.activeElement
    if (opening) {
      box.current = at instanceof HTMLElement && at.matches('[data-composer-input]') ? at : null
      return
    }
    const had = box.current
    box.current = null
    if (had?.isConnected && (!at || at === document.body)) had.focus({ preventScroll: true })
  }, [opening])
}

/**
 * Drawn over the messages while a closed session opens, under the title the header already
 * took from it: the skeleton every open shows. It sits over the turn rail beside the rows,
 * and under the header, the composer and the sessions drawer.
 */
export function OpeningSessionCover() {
  return (
    <div className="absolute inset-0 z-[4] cursor-progress" aria-busy="true" data-testid="session-opening">
      <ChatTranscriptSkeleton />
    </div>
  )
}
