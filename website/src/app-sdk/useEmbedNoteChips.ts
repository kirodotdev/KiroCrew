import { useNoteChips } from '../components/chat/noteChips'
import type { ChatTransport } from '../chat-core/transport/chatTransport'

/**
 * `useNoteChips` for `ChatEmbed`: a note chip posts through the transport's `note`
 * (the app's scoped client, so the host's `allowedApiPaths` grant gates it), and never
 * through the host `onSend`. A note starts no turn, so a send proof waiting on its user
 * row would wait forever.
 */
export function useEmbedNoteChips(note: ChatTransport<unknown>['note'], slot: string, sourceKey: string | null) {
  return useNoteChips(slot, sourceKey, note)
}
