import { expect, vi } from 'vitest'

/** One answer of the gateway's `POST /api/file-kinds`: a status with a body
 *  (an object is sent as JSON, a string as it is), or a rejected request. */
export type FileKindsReply = { status?: number, body: unknown } | 'reject'

/** Answer the prompt stash's `POST /api/file-kinds` probe; every other request
 *  keeps its usual transport. `kinds` names a path's kind (`file` when absent);
 *  `reply`, when given, is the whole answer, which may arrive later. The
 *  returned mock receives each request's `paths`. */
export function stubFileKinds(kinds: Record<string, string> = {}, reply?: FileKindsReply | Promise<FileKindsReply>) {
  const original = globalThis.fetch
  const probe = vi.fn(async (paths: string[]): Promise<Response> => {
    const answer = await (reply ?? { body: { kinds: Object.fromEntries(paths.map(p => [p, kinds[p] ?? 'file'])) } })
    if (answer === 'reject') throw new TypeError('network down')
    const body = typeof answer.body === 'string' ? answer.body : JSON.stringify(answer.body)
    return new Response(body, { status: answer.status ?? 200, headers: { 'Content-Type': 'application/json' } })
  })
  vi.stubGlobal('fetch', (input: RequestInfo | URL, init?: RequestInit) => {
    const url = new URL(String(input), 'http://localhost')
    if (url.pathname !== '/api/file-kinds') return original(input, init)
    expect(init?.method).toBe('POST')
    return probe((JSON.parse(String(init?.body)) as { paths: string[] }).paths)
  })
  return probe
}
