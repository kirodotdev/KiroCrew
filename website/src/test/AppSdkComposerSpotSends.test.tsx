/**
 * A startup component that draws beside send never sends for the person (#27715): its
 * scoped client reads anything it declares but writes only to its own `/api/apps/<name>/`
 * routes, and `useHostSessions().send`, `decide` and `create`, `useChatLauncher().createChat`
 * and an `openChat` that would send all refuse it.
 *
 * `fetch` is stubbed, so a refused write is one that never left the document. Every
 * prefix below is declared, so a refusal here is the spot rule, never an undeclared path.
 */
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { act, renderHook, waitFor } from '@testing-library/react'
import { createElement, type ReactNode } from 'react'
import { Provider } from 'react-redux'
import '../i18n/all'
import { AppApiProvider, useAppApi, useChatLauncher, useHostSessions } from '../app-sdk/index'
import { AppApiPermissionError } from '../app-sdk/apiError'
import { ComposerSpotCallerContext, __resetComposerSpotsForTests, useComposerSpots } from '../app-sdk/composerSpots'
import type { RootState } from '../store'
import { createTestStore } from './helpers'

const OTHER_APP = 'someone-else'

const DECLARED = [
  '=/api/chat', '/api/chat/slots', '/api/autonudge', '/api/ask-question', '/api/config', '/api/%63hat', '/api/apps',
  '/api/approvals', '=/api/dashboard/config',
]

const WAITING_SESSION = {
  key: 'chat-1', title: 'Work', messages: 2, running: true, last_ts: '2026-12-01T10:00:00Z', agent: '',
  pending_approval_info: { origin: 'native', request_id: 'r-1', request_mid: 'm-1', tool: 'shell', tool_input: '', tool_kind: 'execute' },
}

type Write = 'POST' | 'PUT' | 'PATCH' | 'DELETE'

/** `<own>` stands for the calling app's own name. */
const REFUSED_WRITES: ReadonlyArray<readonly [method: Write, path: string, what: string]> = [
  ['POST', '/api/chat', 'sends a message'],
  ['POST', '/api/autonudge', 'arms an auto-nudge that sends'],
  ['POST', '/api/autonudge/l-1/fire', 'fires an auto-nudge into the session'],
  ['POST', '/api/chat/slots/chat-1/question/steer', 'steers the session from its question'],
  ['POST', '/api/chat/slots/chat-1/question/answer', 'answers the session\'s question'],
  ['POST', '/api/chat/slots/chat-1/elicitation', 'answers an elicitation'],
  ['POST', '/api/ask-question/a-1/answer', 'answers an ask-question card'],
  ['PATCH', '/api/chat/slots/chat-1/queue/q-1', 'rewrites a queued message'],
  ['PUT', '/api/config', 'changes the config'],
  ['DELETE', '/api/chat/slots/chat-1', 'deletes a session'],
  ['POST', '/api/chat/slots', 'creates a session'],
  ['POST', '/api/%63hat', 'is /api/chat percent-encoded'],
  ['POST', `/api/apps/${OTHER_APP}/x`, 'is another app\'s route'],
  ['POST', '/api/apps/<own>/x%2F..%2F..%2Fchat', 'climbs out of its own routes with encoded slashes'],
]

let fetchMock: ReturnType<typeof vi.fn>
let navigateFn: ReturnType<typeof vi.fn>
let appSeq = 0

beforeEach(() => {
  fetchMock = vi.fn(async () => new Response('{"ok":true}', { status: 200, headers: { 'Content-Type': 'application/json' } }))
  vi.stubGlobal('fetch', fetchMock)
  navigateFn = vi.fn()
})

afterEach(() => {
  vi.unstubAllGlobals()
  __resetComposerSpotsForTests()
  delete (window as Window & { __mc_chat_launch?: unknown }).__mc_chat_launch
})

function useSendsBesideSend() {
  useComposerSpots()
  return { api: useAppApi(), launcher: useChatLauncher() }
}

function useSendsElsewhere() {
  return { api: useAppApi(), launcher: useChatLauncher() }
}

async function startup(drawsBesideSend: boolean) {
  const name = `app-spot-sends-${++appSeq}`
  const wrapper = ({ children }: { children: ReactNode }) => createElement(ComposerSpotCallerContext.Provider,
    { value: { name, displayName: name } },
    createElement(AppApiProvider, { appName: name, allowedApiPaths: DECLARED, allowedEvents: [], navigateFn }, children))
  const rendered = renderHook(drawsBesideSend ? useSendsBesideSend : useSendsElsewhere, { wrapper })
  await act(async () => {})
  return { ...rendered, name }
}

function write(api: ReturnType<typeof useAppApi>, method: Write, path: string): Promise<unknown> {
  return api.request(path, { method, body: '{"content":"hi"}' })
}

function launchIntent(): unknown {
  return (window as Window & { __mc_chat_launch?: unknown }).__mc_chat_launch
}

function useSessionsBesideSend() {
  useComposerSpots()
  return useHostSessions()
}

function sessionsStartup(drawsBesideSend: boolean) {
  const defaults = createTestStore().getState()
  const store = createTestStore({
    dashboard: { ...defaults.dashboard, slots: [WAITING_SESSION] } as unknown as RootState['dashboard'],
  })
  const name = `app-spot-sessions-${++appSeq}`
  const wrapper = ({ children }: { children: ReactNode }) => createElement(Provider, { store },
    createElement(ComposerSpotCallerContext.Provider, { value: { name, displayName: name } },
      createElement(AppApiProvider, { appName: name, allowedApiPaths: DECLARED, allowedEvents: [], navigateFn }, children)))
  return renderHook(drawsBesideSend ? useSessionsBesideSend : useHostSessions, { wrapper })
}

function writesSent(): string[] {
  return fetchMock.mock.calls
    .map(([input, init]: [RequestInfo | URL, RequestInit | undefined]) => `${(init?.method ?? 'GET').toUpperCase()} ${new URL(String(input), 'http://localhost').pathname}`)
    .filter((call: string) => !call.startsWith('GET '))
}

async function waitingApproval(result: { current: ReturnType<typeof useHostSessions> }) {
  await waitFor(() => expect(result.current.sessions?.[0]?.pendingApproval).toBeTruthy())
  return result.current.sessions![0].pendingApproval!
}

describe('a startup component that draws beside send', () => {
  it.each(REFUSED_WRITES)('cannot %s %s, which %s', async (method, path) => {
    const { result, name } = await startup(true)
    const sent = write(result.current.api, method, path.replace('<own>', name))
    await expect(sent).rejects.toBeInstanceOf(AppApiPermissionError)
    await expect(sent).rejects.toThrow(/draws beside send/)
    expect(fetchMock).not.toHaveBeenCalled()
  })

  it('still reads what it declares', async () => {
    const { result } = await startup(true)
    await result.current.api.get('/api/chat/slots')
    expect(fetchMock).toHaveBeenCalledTimes(1)
  })

  it('still posts to its own app routes', async () => {
    const { result, name } = await startup(true)
    await result.current.api.post(`/api/apps/${name}/save`, { prompt: 'hi' })
    expect(fetchMock).toHaveBeenCalledTimes(1)
  })

  it('still puts to its own app routes', async () => {
    const { result, name } = await startup(true)
    await result.current.api.put(`/api/apps/${name}/prefs`, { open: true })
    expect(fetchMock).toHaveBeenCalledTimes(1)
  })

  it('cannot create a chat', async () => {
    const { result } = await startup(true)
    await expect(result.current.launcher.createChat({ slotKey: 'app-chat-1', agent: 'kirocrew' })).rejects.toThrow(/draws beside send/)
    expect(fetchMock).not.toHaveBeenCalled()
  })

  it('cannot open a chat that sends its message', async () => {
    const { result } = await startup(true)
    expect(() => result.current.launcher.openChat({ message: 'hi' })).toThrow(AppApiPermissionError)
    expect(launchIntent()).toBeUndefined()
    expect(navigateFn).not.toHaveBeenCalled()
  })

  it('can still open a chat that only fills the draft', async () => {
    const { result } = await startup(true)
    result.current.launcher.openChat({ message: 'hi', autoSend: false })
    expect(launchIntent()).toMatchObject({ message: 'hi', autoSend: false })
    expect(navigateFn).toHaveBeenCalledTimes(1)
  })

  it('can open a new incognito chat, which stages its message as a draft', async () => {
    const { result } = await startup(true)
    result.current.launcher.openChat({ message: 'hi', memoryMode: 'incognito' })
    expect(launchIntent()).toMatchObject({ message: 'hi', memoryMode: 'incognito' })
    expect(navigateFn).toHaveBeenCalledWith('/chat?new=1')
  })

  it('can open a new chat outside the session folder, which stages its message as a draft', async () => {
    const { result } = await startup(true)
    result.current.launcher.openChat({ message: 'hi', sessionFolder: false })
    expect(launchIntent()).toMatchObject({ message: 'hi', sessionFolder: false })
    expect(navigateFn).toHaveBeenCalledWith('/chat?new=1')
  })

  it('cannot send into a session it targets', async () => {
    const { result } = await startup(true)
    expect(() => result.current.launcher.openChat({ message: 'hi', slotKey: 'chat-1', memoryMode: 'incognito' })).toThrow(AppApiPermissionError)
    expect(navigateFn).not.toHaveBeenCalled()
  })

  it('cannot decide a tool approval for the person', async () => {
    const { result } = sessionsStartup(true)
    const approval = await waitingApproval(result)
    await expect(result.current.decide(approval, 'approve')).rejects.toThrow(/draws beside send/)
    expect(writesSent()).toEqual([])
  })

  it('cannot create a session for the person', async () => {
    const { result } = sessionsStartup(true)
    await act(async () => {})
    await expect(result.current.create()).rejects.toThrow(/draws beside send/)
    expect(writesSent()).toEqual([])
  })

  it('reads send, decide and create as unavailable', async () => {
    const { result } = sessionsStartup(true)
    await waitFor(() => expect(result.current.can.send).toBe(false))
    expect(result.current.can).toEqual({ sessions: true, send: false, decide: false, create: false })
  })
})

describe('a startup component that does not draw beside send', () => {
  it('still posts through the scoped client, creates a chat and opens a chat that sends', async () => {
    const { result } = await startup(false)
    await result.current.api.post('/api/chat', { message: 'hi', slot: 'chat-1' })
    expect(fetchMock).toHaveBeenCalledTimes(1)
    await result.current.launcher.createChat({ slotKey: 'app-chat-1', agent: 'kirocrew' })
    expect(fetchMock).toHaveBeenCalledTimes(2)
    result.current.launcher.openChat({ message: 'hi' })
    expect(launchIntent()).toMatchObject({ message: 'hi' })
  })

  it('still decides an approval, creates a session and reads both as available', async () => {
    const { result } = sessionsStartup(false)
    const approval = await waitingApproval(result)
    expect(result.current.can).toEqual({ sessions: true, send: true, decide: true, create: true })
    await act(async () => { await result.current.decide(approval, 'approve') })
    await act(async () => { await result.current.create() })
    expect(writesSent()).toEqual(['POST /api/chat/slots/chat-1/approve', 'POST /api/chat/slots'])
  })
})
