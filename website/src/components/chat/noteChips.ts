import { useCallback, useState } from 'react'

import { api } from '../../api/client'

/** Writes *label* into *slot* as the person's note chip pick. */
export type PostOptionNote = (slot: string, label: string) => Promise<unknown>

/**
 * The note chips' host: posting a chip's label as the person's note, and spending the
 * offer once the gateway took it.
 *
 * The note row the post writes ends the follow-up scan (`deriveFollowUpOptions`), so the
 * bar clears for good once that row arrives. Until then the offer is spent here, keyed by
 * session and offering row, so a second click in that gap cannot write a second note.
 *
 * *post* defaults to the dashboard client. The app SDK's `ChatEmbed` passes its app's
 * scoped client instead, so the host app's `allowedApiPaths` grant still gates the post.
 */
export function useNoteChips(slot: string | null, sourceKey: string | null, post: PostOptionNote = api.postOptionNote) {
  const [spentKey, setSpentKey] = useState<string | null>(null)
  const offerKey = slot && sourceKey ? JSON.stringify([slot, sourceKey]) : null
  const spent = offerKey !== null && spentKey === offerKey
  const postNote = useCallback(async (label: string) => {
    if (!slot || offerKey === null) throw new Error('no session')
    await post(slot, label)
    setSpentKey(offerKey)
  }, [slot, offerKey, post])
  return { spent, postNote }
}
