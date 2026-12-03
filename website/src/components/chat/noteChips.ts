import { useCallback, useState } from 'react'

import { api } from '../../api/client'

/**
 * The note chips' host: posting a chip's label as the person's note, and spending the
 * offer once the gateway took it.
 *
 * The note row the post writes ends the follow-up scan (`deriveFollowUpOptions`), so the
 * bar clears for good once that row arrives. Until then the offer is spent here, keyed by
 * session and offering row, so a second click in that gap cannot write a second note.
 */
export function useNoteChips(slot: string | null, sourceKey: string | null) {
  const [spentKey, setSpentKey] = useState<string | null>(null)
  const offerKey = slot && sourceKey ? JSON.stringify([slot, sourceKey]) : null
  const spent = offerKey !== null && spentKey === offerKey
  const postNote = useCallback(async (label: string) => {
    if (!slot || offerKey === null) throw new Error('no session')
    await api.postOptionNote(slot, label)
    setSpentKey(offerKey)
  }, [slot, offerKey])
  return { spent, postNote }
}
