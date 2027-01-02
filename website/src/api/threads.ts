/**
 * Reply threads on a crewmate's chat messages (`dashboard/chat_threads.py`).
 *
 * A thread is the set of replies attached to ONE message of a crewmate's chat,
 * addressed by that message's durable `meta.mid`. Three reads/writes, all
 * through the blessed shared transport so failures carry an `ApiError` with
 * the backend's `code` (`parseErrorCode`) and land in the error journal.
 */

import { apiTransport } from './apiTransport'

const { get, getWithSignal, post, j } = apiTransport

/** `get`, until *signal* aborts when there is one. */
const getUntil = (url: string, signal?: AbortSignal) => (signal ? getWithSignal(url, signal) : get(url))

/** Footer data under one bubble: how many replies, when the last one landed, who took part. */
export interface ThreadSummary {
  count: number
  last_reply_ts: string
  /** Roles in first-appearance order, so the footer's faces read as the thread did. */
  participants: ('user' | 'assistant' | string)[]
}

export interface ThreadReply {
  id: string
  role: 'user' | 'assistant'
  content: string
  ts: string
  /** A crewmate reply's blocked-link records (`link_blocks`): the links its
   *  bubble draws as a Blocked link card. Validated where they are drawn. */
  link_blocks?: unknown
  /** A crewmate reply's credential records (`redactions`): what its lock tags
   *  draw from. Validated where they are drawn. */
  redactions?: unknown
}

export interface ThreadParent {
  mid: string
  role: 'user' | 'assistant' | string
  content: string
  ts: string
  /** The parent's blocked-link records when the crewmate wrote it. */
  link_blocks?: unknown
  /** The parent's credential records when the crewmate wrote it. */
  redactions?: unknown
}

export interface ThreadDetail {
  parent: ThreadParent
  replies: ThreadReply[]
  /** The crewmate is still writing its reply in this thread. */
  in_flight: boolean
}

export const threadsQueryKey = (slot: string) => ['chat-threads', slot] as const
export const threadQueryKey = (slot: string, mid: string) => ['chat-thread', slot, mid] as const

export const threadsApi = {
  summary: (slot: string, signal?: AbortSignal): Promise<{ threads: Record<string, ThreadSummary> }> =>
    getUntil(`/api/chat/threads?slot=${encodeURIComponent(slot)}`, signal).then(j) as Promise<{ threads: Record<string, ThreadSummary> }>,

  detail: (slot: string, mid: string, signal?: AbortSignal): Promise<ThreadDetail> =>
    getUntil(`/api/chat/threads/${encodeURIComponent(mid)}?slot=${encodeURIComponent(slot)}`, signal).then(j) as Promise<ThreadDetail>,

  /** `replyId` (32 hex, minted per send) makes the send idempotent: re-sending
   *  the same id after a lost response returns the stored reply (`duplicate`)
   *  instead of storing it twice and running a second turn. */
  reply: (slot: string, mid: string, text: string, replyId?: string): Promise<{ reply: ThreadReply; run_id: string; duplicate?: boolean }> =>
    post(`/api/chat/threads/${encodeURIComponent(mid)}/reply`, { slot_key: slot, text, ...(replyId ? { reply_id: replyId } : {}) }).then(j) as Promise<{ reply: ThreadReply; run_id: string; duplicate?: boolean }>,
}
