/** A small copy of the server's transcript pages, for tests that page, jump and
 *  join against real requests.
 *
 *  It answers `GET /api/chat/slots/{slot}` the way the gateway does:
 *   - `limit` and `before` cut one page, `next_before` is the position of its
 *     first row, `total` counts every row of the chat;
 *   - a page over the byte budget loses rows at its OLD end, never the newest;
 *   - `around` / `around_ts` put that row in the middle and add `around_index`: the row
 *     with both, else the newest with the id;
 *     an unknown row is a 404 with code `message_not_found`; a server that does
 *     not know `around` ignores it and answers the newest page;
 *   - `prompt_above=1` adds the newest prompt above the page. */
import type { ChatMessage } from '../types'

export interface FakeTranscript {
  rows: ChatMessage[]
  /** The reply in flight: one trailing row with no id, as the gateway adds while it
   *  streams. Without text it holds a position and is not sent. */
  streaming: string | null
  knowsAround: boolean
  /** Bytes of JSON one page holds. */
  pageBytes: number
  /** The query of every transcript read, oldest first. */
  reads: URLSearchParams[]
  /** The next reads answer this status instead. */
  failWith: number | null
  append: (...rows: ChatMessage[]) => void
  /** Cut the chat back to its first `count` rows. */
  rewindTo: (count: number) => void
  answer: (query: URLSearchParams) => { status: number; body: Record<string, unknown> }
  /** Stand-in for `fetch`; every other URL answers an empty object. */
  fetch: (input: RequestInfo | URL, init?: RequestInit) => Promise<Response>
  /** Keep answers back until the returned function runs. */
  hold: () => () => void
}

const START = Date.parse('2026-12-01T00:00:00.000Z')

/** One saved row. Even positions are prompts, odd ones replies, unless `role` says otherwise. */
export function savedRow(i: number, over: Partial<ChatMessage> = {}): ChatMessage {
  const role = over.role ?? (i % 2 ? 'assistant' : 'user')
  return {
    role, content: `row ${i}`, cls: role === 'user' ? 'msg msg-u' : 'msg msg-a',
    ts: new Date(START + i * 1000).toISOString(), ...over,
    meta: { mid: `m-${i}`, ...over.meta },
  }
}

export const savedRows = (count: number, from = 0): ChatMessage[] =>
  Array.from({ length: count }, (_, i) => savedRow(from + i))

const json = (status: number, body: unknown) =>
  new Response(JSON.stringify(body), { status, headers: { 'content-type': 'application/json' } })

export function fakeTranscriptServer(slot: string, rows: ChatMessage[]): FakeTranscript {
  let gate: Promise<void> | null = null

  const pageOf = (end: number, limit: number): { start: number; messages: ChatMessage[] } => {
    const all = wireRows()
    const first = Math.max(0, end - limit)
    let start = end
    let bytes = 0
    for (let i = end - 1; i >= first; i--) {
      bytes += JSON.stringify(all[i]).length + 2
      if (i < end - 1 && bytes > server.pageBytes) break
      start = i
    }
    return { start, messages: all.slice(start, end) }
  }

  const wireRows = (): ChatMessage[] => server.streaming === null
    ? server.rows
    : [...server.rows, { role: 'streaming', content: server.streaming, cls: 'msg msg-a', meta: {} }]

  const server: FakeTranscript = {
    rows: [...rows],
    streaming: null,
    knowsAround: true,
    pageBytes: 1_500_000,
    reads: [],
    failWith: null,
    append: (...added) => { server.rows = [...server.rows, ...added] },
    rewindTo: count => { server.rows = server.rows.slice(0, count) },
    answer: query => {
      if (server.failWith !== null) return { status: server.failWith, body: { error: 'down' } }
      const all = wireRows()
      const limit = Number(query.get('limit') ?? 200)
      let end = Math.min(all.length, query.has('before') ? Number(query.get('before')) : all.length)
      let index: number | null = null
      if (server.knowsAround && query.has('around')) {
        const mid = query.get('around')
        const ts = query.get('around_ts')
        index = all.findIndex(m => !!ts && m.ts === ts && (!mid || m.meta?.mid === mid))
        if (index < 0 && mid) index = all.findLastIndex(m => m.meta?.mid === mid)
        if (index < 0) return { status: 404, body: { error: 'no such message', code: 'message_not_found' } }
        end = Math.min(all.length, index + Math.ceil(limit / 2))
      }
      let page = pageOf(end, limit)
      // The row asked for is never cut away: rows after it go first.
      while (index !== null && page.start > index) page = pageOf(--end, limit)
      const above = all.slice(0, page.start).findLastIndex(m => m.role === 'user')
      return {
        status: 200,
        body: {
          key: slot, messages: page.messages.filter(m => m.role !== 'streaming' || m.content), running: server.streaming !== null, queue: [],
          total: all.length, next_before: page.start, has_more: page.start > 0,
          ...(index === null ? {} : { around_index: index }),
          ...(query.get('prompt_above') === '1' ? { prompt_above: above < 0 ? null : { index: above, message: all[above] } } : {}),
        },
      }
    },
    fetch: async (input, init) => {
      const url = new URL(String(input instanceof Request ? input.url : input), 'http://gateway.test')
      if (url.pathname !== `/api/chat/slots/${encodeURIComponent(slot)}`) return json(200, {})
      server.reads.push(url.searchParams)
      const signal = init?.signal
      if (gate) {
        await new Promise<void>((resolve, reject) => {
          const stop = () => reject(new DOMException('Aborted', 'AbortError'))
          if (signal?.aborted) stop()
          else signal?.addEventListener('abort', stop, { once: true })
          void gate?.then(resolve)
        })
      }
      const { status, body } = server.answer(url.searchParams)
      return json(status, body)
    },
    hold: () => {
      let open = () => {}
      gate = new Promise<void>(resolve => { open = resolve })
      return () => { gate = null; open() }
    },
  }
  return server
}
