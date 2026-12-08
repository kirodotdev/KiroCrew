import { useCallback } from 'react'

import { useNoteChips } from '../components/chat/noteChips'
import type { AppApi } from './scopedApi'

/** The slot's note route; the `/api/chat` grant the embed already needs covers it. */
export const embedNotePath = (slot: string) => `/api/chat/slots/${encodeURIComponent(slot)}/note`

/**
 * `useNoteChips` for `ChatEmbed`: a note chip posts through the app's scoped client, so the
 * host's `allowedApiPaths` grant gates it, and never through the host `onSend`. A note
 * starts no turn, so a send proof waiting on its user row would wait forever.
 */
export function useEmbedNoteChips(api: AppApi, slot: string, sourceKey: string | null) {
  const post = useCallback(
    (target: string, label: string) => api.post(embedNotePath(target), { content: label, source: 'follow-up chip', optionAction: 'note' }),
    [api],
  )
  return useNoteChips(slot, sourceKey, post)
}
