/**
 * What a command card shows beside the gateway's own record of the request: the colours of its
 * Bot's Dashboard page, and the picture the Bot drew for that very command. Neither can be missed:
 * the card stands without them in its own colours.
 */
import { apiTransport } from './apiTransport'
import type { CardLook } from './decisionCards'

export interface CommandFace { look?: CardLook; picture?: string }

/** A card waits for its face no longer than this, so it never changes its look while it is read. */
const FACE_WAIT_MS = 2500
const PICTURE = /^data:image\/svg\+xml;base64,[A-Za-z0-9+/=]+$/

/** One read for each card, kept for as long as it waits. *picture* is the id its row names. */
export function commandFaceQuery(cardId: string, slot: string, picture = '') {
  return {
    queryKey: ['command-card-face', cardId, picture] as const,
    queryFn: async (): Promise<CommandFace> => {
      const { getWithSignal, j } = apiTransport
      const v = await getWithSignal(`/api/command-cards/${encodeURIComponent(slot)}/face?picture=${encodeURIComponent(picture)}`, AbortSignal.timeout(FACE_WAIT_MS)).then(j) as CommandFace | null
      return { look: v?.look, picture: typeof v?.picture === 'string' && PICTURE.test(v.picture) ? v.picture : undefined }
    },
    retry: false,
    // The gateway may be this very computer, which a browser with no network still reaches.
    networkMode: 'always' as const,
    staleTime: Infinity,
  }
}
