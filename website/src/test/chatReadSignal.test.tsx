/**
 * A query about a chat stops asking once nobody shows it.
 *
 * While a starting gateway still rebuilds a chat, the transport asks a read of it again for a
 * minute (`api/sessionLoading.ts`), and each ask holds a place in the read line that the page
 * the person went to needs. Only the query's `signal` says that its last reader has left.
 */
import type { ReactNode } from 'react'
import { readdirSync, readFileSync } from 'node:fs'
import { join } from 'node:path'
import ts from 'typescript'
import { afterEach, describe, expect, it, vi } from 'vitest'
import { renderHook } from '@testing-library/react'
import { QueryClientProvider } from '@tanstack/react-query'
import { newQueryClient } from '../api/queryClient'
import { SESSION_LOADING_WAIT_MS } from '../api/sessionLoading'
import { useSlotEnvironmentPlacement } from '../components/sessionEnvironmentHooks'
import { useChatPins } from '../hooks/useChatPins'
import { useSlotSelectionCapabilitiesQuery } from '../pages/chat/page/sessionPicks'

describe('a chat that is left while it loads', () => {
  afterEach(() => {
    vi.useRealTimers()
    vi.unstubAllGlobals()
  })

  it.each([
    ['its environment', () => useSlotEnvironmentPlacement('chat-1')],
    ['its composer choices', () => useSlotSelectionCapabilitiesQuery('chat-1')],
    ['its pins', () => useChatPins('chat-1')],
  ])('is not asked for %s again', async (_what, useRead) => {
    vi.useFakeTimers()
    const asked = vi.fn(async (_url: string) => new Response(JSON.stringify({ code: 'session_loading' }), { status: 409 }))
    vi.stubGlobal('fetch', asked)
    const client = newQueryClient()
    const { unmount } = renderHook(() => useRead(), {
      wrapper: ({ children }: { children: ReactNode }) => <QueryClientProvider client={client}>{children}</QueryClientProvider>,
    })
    await vi.advanceTimersByTimeAsync(0)
    expect(asked).toHaveBeenCalledTimes(1)
    unmount()
    await vi.advanceTimersByTimeAsync(SESSION_LOADING_WAIT_MS)
    expect(asked).toHaveBeenCalledTimes(1)
  })
})

describe('every query that reads a chat', () => {
  const SRC = join(__dirname, '..')
  const sources = readdirSync(SRC, { recursive: true, encoding: 'utf8' })
    .map(path => path.replaceAll('\\', '/'))
    .filter(path => /\.tsx?$/.test(path) && !/\.test\.|^test\//.test(path))
    .map(path => ({ path, text: readFileSync(join(SRC, path), 'utf8') }))

  /** Each property assignment of *text* that *wanted* names, and its value's source. */
  const properties = (path: string, text: string, wanted: (name: string) => boolean): Array<[string, string]> => {
    const file = ts.createSourceFile(path, text, ts.ScriptTarget.Latest, true, path.endsWith('x') ? ts.ScriptKind.TSX : ts.ScriptKind.TS)
    const found: Array<[string, string]> = []
    const visit = (node: ts.Node): void => {
      if (ts.isPropertyAssignment(node) && wanted(node.name.getText(file))) found.push([node.name.getText(file), node.initializer.getText(file)])
      ts.forEachChild(node, visit)
    }
    visit(file)
    return found
  }

  // `dashboard/tab_waits.py`: a chat in the path or in `?slot=`, and what needs every chat...
  const HELD = /\/api\/chat\/slots\/('|follow-default)|[?&]slot=|\/api\/crew-board/
  // ...less what it answers without the chat (`ANSWERED_WITHOUT_THE_CHAT`).
  const NOT_HELD = /\/api\/(slash-commands|knowledge\/|effort-levels|mcp\/active|guide\/|cards\/|usage\/|telemetry\/)/
  const WRITES = /\b(post|put|del|patch)\(|method: '/
  const CALLS = /\b(?:api|client|pinsApi|threadsApi)\.(\w+)\(|\b(readCrewWorkers)\(/g

  it('hands its signal to the read', () => {
    const reads = new Set(sources.filter(({ path }) => path.startsWith('api/')).flatMap(({ path, text }) =>
      properties(path, text, () => true)
        // One with a deadline of its own ends by itself.
        .filter(([, value]) => value.includes('=>') && HELD.test(value) && !NOT_HELD.test(value) && !WRITES.test(value) && !value.includes('Deadline('))
        .map(([name]) => name)))
    expect(reads).toContain('chatSlotEnvironment')
    // Whose address is made elsewhere.
    for (const name of ['chatSlotDetail', 'crewPeerGet', 'readCrewWorkers']) reads.add(name)
    const deaf = sources.filter(({ text }) => text.includes('queryFn')).flatMap(({ path, text }) =>
      properties(path, text, name => name === 'queryFn')
        .filter(([, value]) => [...value.matchAll(CALLS)].some(call => reads.has(call[1] ?? call[2])) && !/\bsignal\b/.test(value))
        .map(([, value]) => `${path}: ${value.split('\n')[0]}`))
    // A press reads the count once, with no reader to leave (`queryClient.fetchQuery`).
    expect(deaf).toEqual(['pages/settings/FollowDefaultModelAction.tsx: () => api.chatSlotsFollowDefaultCount()'])
  })
})
