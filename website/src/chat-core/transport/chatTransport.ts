/**
 * The one seam between an embedded chat and the server it talks to.
 *
 * `ChatEmbed` renders a conversation and lets a person send, stop, answer an
 * approval or a question, post a note and attach a file. Every one of those
 * reaches the server through a `ChatTransport`, so the same chat can run over
 * a different server API by swapping the transport. Today there is one:
 * `AppKitTransport` (`app-sdk/appKitTransport.ts`), the dashboard `/api` routes
 * over the host app's scoped client.
 *
 * Rules every transport keeps:
 * - A member that is missing turns its part off. An absent `upload` hides the
 *   attach control; an absent picker read keeps that menu closed. Leaving a
 *   member out only removes, as the embed's `hide` prop does.
 * - Grant checks are the transport's. The app-kit transport adds `upload` and
 *   the picker reads only when the host app declared their paths.
 * - Each call keeps the error semantics of the client under it, so the embed's
 *   receipt, rollback and hand-back rules read its failures the same way.
 *
 * Types only: this module adds no runtime code and imports no client.
 */
import type { SendWire } from './sendTurn'
import type { StopOutcome } from '../stop/useStopPress'
import type { ComposerPickerSource } from '../composer/pickerSource'

/** The request an approval decision is bound to: the row's own request id and
 *  its `request_mid`, so a card left up for one request never decides a later
 *  request that reuses its id. */
export interface ChatApprovalTarget {
  id: string
  mid: string
}

/** The four question routes of one slot. `path` names a route for the
 *  provenance check a caller makes on an unreadable 2xx. */
export interface ChatQuestionSource {
  read(slot: string): Promise<unknown>
  post<T = unknown>(slot: string, action: 'answer' | 'steer' | 'dismiss', body: Record<string, unknown>): Promise<T>
  path(slot: string, action?: 'answer' | 'steer' | 'dismiss'): string
}

export interface ChatTransport<Page> {
  /** One page of the slot: the newest `limit` rows, folded onto `held`, the
   *  page already on screen, when the transport reads incrementally. */
  readPage(slot: string, limit: number, held: Page | undefined): Promise<Page>
  /** The chat-core send wire; `sendTurn` reads its receipt. */
  send: SendWire
  /** One press of Stop; `force` is the second, deliberate press. */
  stop(slot: string, force: boolean): Promise<StopOutcome>
  /** Answer one pending tool approval. */
  approve(slot: string, decision: string, target: ChatApprovalTarget): Promise<unknown>
  /** Add a follow-up chip's label to the conversation as a note. */
  note(slot: string, label: string): Promise<unknown>
  /** Upload one multipart body. Absent: no attach control. */
  upload?: (body: FormData, signal: AbortSignal) => Promise<Response>
  /** The `/` and `@` menus' reads; a read left out keeps its menu closed. */
  pickers: ComposerPickerSource
  /** The slot's pending question cards. */
  questions: ChatQuestionSource
}
