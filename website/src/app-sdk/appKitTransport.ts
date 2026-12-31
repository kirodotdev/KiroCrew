/**
 * `ChatEmbed`'s transport over the dashboard `/api` routes (`ChatTransport`).
 *
 * Every call goes through the host app's scoped client, so the app's declared
 * `allowedApiPaths` gate each one exactly as they did when the embed made the
 * calls itself:
 *
 * - read a page     `GET  /api/chat/slots/{slot}?limit=N` with the held cursor (`embedIncrementalRead`)
 * - send            `POST /api/chat?ws=1` (`appSendWire`)
 * - stop            `POST /api/chat/slots/{slot}/stop[?force=true]` (`embedStopTransport`)
 * - approve         `POST /api/chat/slots/{slot}/approve`
 * - note            `POST /api/chat/slots/{slot}/note`
 * - question        `GET  /api/chat/slots/{slot}/question`, `POST .../question/{answer,steer,dismiss}`
 * - upload          `POST /api/upload/file`, only when the app declared it
 * - pickers         `GET  /api/slash-commands`, `GET /api/file-search`, each only when declared
 *
 * The declared paths are read off the provider directly (not through
 * `useAppInfo`, which throws without one), so a surface with no provider
 * fails CLOSED: no upload, no pickers.
 */
import { useContext, useMemo } from 'react'
import type { ChatQuestionSource, ChatTransport } from '../chat-core/transport/chatTransport'
import { AppSdkContext, apiPathAllowed, type AppApi } from './scopedApi'
import { appApiSendWire } from './appSendWire'
import { sendEmbedStop } from './embedStopTransport'
import { embedReadPath, isEmbedCursor, mergeEmbedRead, type EmbedCursor } from './embedIncrementalRead'
import { embedPickerSource } from './embedPickerSource'
import { COMPOSER_UPLOAD_PATH } from '../utils/composerUpload'

/** The page fields the incremental read folds (`mergeEmbedRead`). */
export interface AppKitPage {
  messages?: unknown[]
  next_before?: number
  cursor?: EmbedCursor
  delta?: unknown
}

const slotPath = (slot: string) => `/api/chat/slots/${encodeURIComponent(slot)}`

/** The slot's note route; the `/api/chat` grant the embed already needs covers it. */
export const embedNotePath = (slot: string) => `${slotPath(slot)}/note`
/** The slot's question routes. */
export const embedQuestionPath = (slot: string) => `${slotPath(slot)}/question`

const NO_PATHS: readonly string[] = []

/** The app-kit transport's members that depend only on the scoped client. */
function clientMembers<Page extends AppKitPage>(api: AppApi): Pick<ChatTransport<Page>, 'readPage' | 'stop' | 'approve' | 'note' | 'questions'> {
  const questions: ChatQuestionSource = {
    read: slot => api.get<unknown>(embedQuestionPath(slot)),
    post: <T>(slot: string, action: 'answer' | 'steer' | 'dismiss', body: Record<string, unknown>) =>
      api.post<T>(`${embedQuestionPath(slot)}/${action}`, body),
    path: (slot, action) => (action ? `${embedQuestionPath(slot)}/${action}` : embedQuestionPath(slot)),
  }
  return {
    // Incremental: the held page's cursor is echoed, and only the rows after
    // it come back while the rest still render the same. A delta that does
    // not fit is read again whole.
    readPage: async (slot, limit, held) => {
      const sent = isEmbedCursor(held?.cursor) ? held.cursor : null
      const res = await api.get<Page>(embedReadPath(slot, limit, sent))
      return mergeEmbedRead(held, sent, res) ?? api.get<Page>(embedReadPath(slot, limit, null))
    },
    stop: (slot, force) => sendEmbedStop(api, slot, force),
    approve: (slot, decision, target) => api.post(`${slotPath(slot)}/approve`, {
      action: decision,
      origin: 'native',
      request_id: target.id,
      request_mid: target.mid,
    }),
    note: (slot, label) => api.post(embedNotePath(slot), { content: label, source: 'follow-up chip', optionAction: 'note' }),
    questions,
  }
}

/**
 * The transport for this app's embed. `agent` and the app's name ride the
 * send (`appApiSendWire`). Each member keeps the identity the embed's own
 * calls had, so a re-render rebuilds only what its inputs changed.
 */
export function useAppKitTransport<Page extends AppKitPage>(api: AppApi, appName: string, agent?: string): ChatTransport<Page> {
  const allowedPaths = useContext(AppSdkContext)?.info.permissions.api ?? NO_PATHS
  const uploadGranted = apiPathAllowed(allowedPaths, COMPOSER_UPLOAD_PATH)
  const client = useMemo(() => clientMembers<Page>(api), [api])
  const send = useMemo(() => appApiSendWire(api, agent, appName), [api, agent, appName])
  const pickers = useMemo(() => embedPickerSource(api, appName, allowedPaths), [api, appName, allowedPaths])
  // `raw` forwards the multipart body untouched (no JSON content type),
  // through the same declared-path check as every other scoped call.
  const upload = useMemo(
    () => (uploadGranted
      ? (body: FormData, signal: AbortSignal) => api.raw(COMPOSER_UPLOAD_PATH, { method: 'POST', body, signal })
      : undefined),
    [api, uploadGranted],
  )
  return useMemo(() => ({ ...client, send, pickers, ...(upload ? { upload } : {}) }), [client, send, pickers, upload])
}
