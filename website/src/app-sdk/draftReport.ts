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
import { useCallback, useEffect, useRef, useState } from 'react'
import { capabilityUsable } from '../api/sharedCrewUi'
import { useSharedCrewCapabilities } from '../hooks/sharedCrew/useSharedCrew'
import { keepDraft, releaseKeptDrafts } from '../hooks/sharedCrew/sharedCrewSocket'

/** The chat page's draft lapse (`presence.DRAFT_IDLE_SECONDS`). */
export const EMBED_DRAFT_IDLE_MS = 60_000

/**
 * The embed's draft is held while the host page is shown, the composer is not
 * empty, and the person edited it in this slot within the last
 * `EMBED_DRAFT_IDLE_MS`. Call `noteEdit` on each edit of theirs and when a
 * failed send gives their text back; a slot switch's restored draft does not
 * count. A send or a clear empties the composer, which releases the hold.
 */
export function useEmbedDraftPresence(slotKey: string, hostActive: boolean, draft: string) {
  const { capabilities } = useSharedCrewCapabilities()
  const [holder] = useState<object>(() => ({}))
  const [editedSlot, setEditedSlot] = useState<string | null>(null)
  const idleTimer = useRef<ReturnType<typeof setTimeout> | undefined>(undefined)
  const noteEdit = useCallback(() => {
    setEditedSlot(slotKey)
    clearTimeout(idleTimer.current)
    idleTimer.current = setTimeout(() => setEditedSlot(null), EMBED_DRAFT_IDLE_MS)
  }, [slotKey])
  useEffect(() => () => clearTimeout(idleTimer.current), [])
  const open = hostActive && capabilityUsable(capabilities.presence) && editedSlot === slotKey && draft.trim() !== ''
  useEffect(() => {
    if (!open) return
    keepDraft(holder, slotKey, true)
    return () => keepDraft(holder, slotKey, false)
  }, [holder, open, slotKey])
  return noteEdit
}

/**
 * Report drafts this page keeps for other sessions: call
 * `reportDraft(sessionKey, true)` while a kept draft is not empty and
 * `reportDraft(sessionKey, false)` once it is sent or cleared, from an effect or
 * an event handler, never while rendering. Several sessions may be open at
 * once. Everything this hook reported is cleared when the component unmounts
 * (level 85).
 */
export function useDraftReport(): (sessionKey: string, open: boolean) => void {
  const [holder] = useState<object>(() => ({}))
  useEffect(() => () => releaseKeptDrafts(holder), [holder])
  return useCallback((sessionKey: string, open: boolean) => keepDraft(holder, sessionKey, open), [holder])
}
