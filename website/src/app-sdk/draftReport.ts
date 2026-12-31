/**
 * Drafts on the gateway's content-free presence channel, for an app page.
 *
 * `useEmbedDraftPresence` holds `ChatEmbed`'s draft as a kept draft for the
 * embed's slot, not as the socket's activity report: a tab has one socket and
 * the gateway one activity entry per socket, so a chat page beside the embed
 * would overwrite it. An app send with `hold_for_draft` then waits while the
 * person drafts in the embed.
 *
 * `useDraftReport` is for drafts the app keeps for sessions whose embed is not
 * mounted (a queue of cards, each with its unsent reply). A kept draft counts
 * until the app clears it, the page unmounts, or the tab's socket closes; it has
 * no idle lapse. Either way only a session key and an open/empty flag leave the
 * browser, never the draft.
 */
import { useCallback, useEffect, useRef, useState, useSyncExternalStore } from 'react'
import { capabilityUsable } from '../api/sharedCrewUi'
import { useSharedCrewCapabilities } from '../hooks/sharedCrew/useSharedCrew'
import { keepDraft, keptDraftRefused, onKeptDraftRefused, releaseKeptDrafts, watchKeptDraftRefusals } from '../hooks/sharedCrew/sharedCrewSocket'

/** The chat page's draft lapse (`presence.DRAFT_IDLE_SECONDS`). */
export const EMBED_DRAFT_IDLE_MS = 60_000

/**
 * The embed's draft is held while the host page is shown, the composer is not
 * empty, and the person edited it since the embed last switched to this slot,
 * within the last `EMBED_DRAFT_IDLE_MS`. Call `noteEdit` on each edit of theirs
 * and when a failed send gives their text back; a slot switch's restored draft
 * does not count. A send or a clear empties the composer, which releases the hold.
 */
export function useEmbedDraftPresence(slotKey: string, hostActive: boolean, draft: string) {
  const { capabilities } = useSharedCrewCapabilities()
  const [holder] = useState<object>(() => ({}))
  const [edited, setEdited] = useState(false)
  const [shownSlot, setShownSlot] = useState(slotKey)
  // A switch forgets the edit in this same render, so coming back to a slot
  // does not hold the draft it restores.
  if (shownSlot !== slotKey) {
    setShownSlot(slotKey)
    setEdited(false)
  }
  const idleTimer = useRef<ReturnType<typeof setTimeout> | undefined>(undefined)
  const noteEdit = useCallback(() => {
    setEdited(true)
    clearTimeout(idleTimer.current)
    idleTimer.current = setTimeout(() => setEdited(false), EMBED_DRAFT_IDLE_MS)
  }, [])
  useEffect(() => () => clearTimeout(idleTimer.current), [slotKey])
  const open = hostActive && capabilityUsable(capabilities.presence) && edited && draft.trim() !== ''
  useEffect(() => {
    if (!open) return
    keepDraft(holder, slotKey, true)
    return () => keepDraft(holder, slotKey, false)
  }, [holder, open, slotKey])
  // The Gateway was full and did not hold this draft: the embed says so.
  const refused = useSyncExternalStore(watchKeptDraftRefusals, () => keptDraftRefused(slotKey)) && open
  return [noteEdit, refused] as const
}

/**
 * Report drafts this page keeps for other sessions: call
 * `reportDraft(sessionKey, true)` while a kept draft is not empty and
 * `reportDraft(sessionKey, false)` once it is sent or cleared, from an effect or
 * an event handler, never while rendering. Several sessions may be open at
 * once. Everything this hook reported is cleared when the component unmounts
 * (level 95).
 *
 * `onRefused(sessionKey)` runs when the Gateway is full and does not hold a
 * session reported open, so the page can tell the person that sends there will
 * not wait. The session stays reported and is sent again when this tab clears
 * another kept draft, reports it again, or reconnects.
 */
export function useDraftReport(onRefused?: (sessionKey: string) => void): (sessionKey: string, open: boolean) => void {
  const [holder] = useState<object>(() => ({}))
  const refusedRef = useRef(onRefused)
  useEffect(() => { refusedRef.current = onRefused })
  useEffect(() => {
    onKeptDraftRefused(holder, sessionKey => refusedRef.current?.(sessionKey))
    return () => { onKeptDraftRefused(holder, null); releaseKeptDrafts(holder) }
  }, [holder])
  return useCallback((sessionKey: string, open: boolean) => keepDraft(holder, sessionKey, open), [holder])
}
