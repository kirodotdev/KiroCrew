/**
 * A streamed frame replaces only the newest message (and the array). The
 * chat page's whole-transcript derivations that read message text must not
 * read the settled messages again on that frame: the navigation links, the
 * turn list, the Web Preview signal and the plan task id. A row the store
 * replaces is a new object, so it is scanned again.
 */
import { describe, it, expect, onTestFinished } from 'vitest'
import { renderHook } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import type { ReactNode } from 'react'
import { useChatNavigation } from '../hooks/useChatNavigation'
import { extractChatLinks } from '../utils/extractChatLinks'
import { detectPreviewUrl } from '../utils/detectPreviewUrl'
import { planTaskIdOf } from '../pages/chat/page/pageEnvironment'
import { isHiddenReplyAt } from '../app-sdk/turnPolicyBlock'
import { applyRunningState, buildMessageToDisplayIdx, createTurnGrouper } from '../pages/chat/groupDisplayItems'
import type { ChatMessage } from '../types'

const reads = new Map<ChatMessage, number>()

/** A message whose `content` getter counts each read. */
function row(role: string, text: string, i: number): ChatMessage {
  const m = { role, cls: '', ts: `t${String(i).padStart(7, '0')}`, meta: { mid: `m${i}` } } as unknown as ChatMessage
  Object.defineProperty(m, 'content', { enumerable: true, get() { reads.set(m, (reads.get(m) ?? 0) + 1); return text } })
  return m
}

const reply = 'A reply with `code` and some prose that runs on so the row has weight. '.repeat(20)

const STEER_NOTE = '[STEERING steer-0a1b2c3d-4e5f-4a6b-8c7d-9e0f1a2b3c4d: Stopped retrying the blocked command.]'
const BLOCKED_NOTICE =
  '[Tool blocked — reason sent to the agent] policy\n[Kiro Crew host notice] The tool call you just made ' +
  'was blocked by a Kiro Crew safety policy.\n\nBlocked: Running: bash -c x: Blocked by security policy: deny-rule\n'

/** Ordinary turns, after the two rows `isHiddenReplyAt` hides: an invisible-only
 *  reply and a steering-only reply in a turn a policy blocked. */
function settledRows(n: number): ChatMessage[] {
  const out: ChatMessage[] = [
    row('user', 'Patrol', 1), row('assistant', '\u200b', 2),
    row('user', 'Check the state', 3), row('inject', BLOCKED_NOTICE, 4), row('assistant', STEER_NOTE, 5),
  ]
  for (let i = 6; out.length < n - 1; i++) out.push(i % 2 ? row('assistant', reply, i) : row('user', `Question ${i}\nover two lines`, i))
  return out
}

const FRAMES = 60
const displayIndex = (group: ReturnType<typeof createTurnGrouper>, ms: ChatMessage[]) =>
  buildMessageToDisplayIdx(applyRunningState(group(ms), true))

function renderNav(first: ChatMessage[]) {
  const client = new QueryClient()
  const wrapper = ({ children }: { children: ReactNode }) => <QueryClientProvider client={client}>{children}</QueryClientProvider>
  const group = createTurnGrouper()
  const hook = renderHook(({ ms }) => useChatNavigation(ms, displayIndex(group, ms)), { wrapper, initialProps: { ms: first } })
  onTestFinished(() => { hook.unmount(); client.clear() })
  return hook
}

describe('settled message text read again per streamed frame', () => {
  it.each([50, 500, 2000])('%i loaded rows', (n) => {
    const settled = settledRows(n)
    expect([1, 4].map(i => isHiddenReplyAt(settled[i], settled, i))).toEqual([true, true])
    const settledReads = () => settled.reduce((sum, m) => sum + (reads.get(m) ?? 0), 0)
    const frame = (f: number) => [...settled, row('assistant', `Streaming ${'x'.repeat(f + 1)}`, 9_000_000)]
    const first = frame(0)
    extractChatLinks(first)
    detectPreviewUrl(first)
    planTaskIdOf(first)
    const nav = renderNav(first)
    const perFrame: Record<string, number> = {}
    const count = (name: string, run: (ms: ChatMessage[]) => void) => {
      reads.clear()
      for (let f = 1; f <= FRAMES; f++) run(frame(f))
      perFrame[name] = settledReads() / FRAMES
    }
    count('extractChatLinks', ms => { extractChatLinks(ms) })
    count('detectPreviewUrl', ms => { detectPreviewUrl(ms) })
    count('planTaskIdOf', ms => { planTaskIdOf(ms) })
    count('useChatNavigation', ms => { nav.rerender({ ms }) })
    expect({ rows: n, ...perFrame }).toEqual({ rows: n, extractChatLinks: 0, detectPreviewUrl: 0, planTaskIdOf: 0, useChatNavigation: 0 })
  })

  it('scans a replaced row again', () => {
    const before = [row('user', 'Start the app', 0), row('assistant', 'Working on it.', 1), row('user', 'And then?', 2), row('assistant', 'Done.', 3)]
    const nav = renderNav(before)
    expect(extractChatLinks(before)).toEqual([])
    expect(detectPreviewUrl(before)).toBeNull()
    expect(planTaskIdOf(before)).toBe('')
    expect(nav.result.current.sections.map(s => [s.prompt, s.response])).toEqual([['Start the app', 'Working on it.'], ['And then?', 'Done.']])

    const after = [...before]
    after[0] = row('user', 'Start   the\napp, see [the guide](https://example.com/guide)', 0)
    after[1] = row('assistant', 'Serving at http://localhost:5173 <!-- plan_task_id:t-9 -->', 1)
    nav.rerender({ ms: after })
    expect(extractChatLinks(after).map(l => [l.url, l.label, l.msgIdx])).toEqual([['https://example.com/guide', 'the guide', 0]])
    expect(detectPreviewUrl(after)).toEqual({ url: 'http://localhost:5173', source: 'heuristic' })
    expect(planTaskIdOf(after)).toBe('t-9')
    expect(nav.result.current.sections.map(s => [s.prompt, s.response])).toEqual([
      ['Start the app, see [the guide](https://example.com/guide)', 'Serving at http://localhost:5173 <!-- plan_task_id:t-9 -->'],
      ['And then?', 'Done.'],
    ])
  })
})
