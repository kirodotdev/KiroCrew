/**
 * A load of the chat page that is taken elsewhere before its chat is on screen: a link the
 * desktop app opened with, or a press on the sidebar. Its chat is no longer coming, so the
 * reads of the page it went to may not wait for it (`lib/firstScreen`).
 */
import { act, screen } from '@testing-library/react'
import { useNavigate } from 'react-router-dom'
import { afterEach, beforeEach, expect, it, vi } from 'vitest'
import type { EarlyChat } from '../api/earlyChat'
import App from '../App'
import { beginFirstScreen, firstScreenOver, noteSocketSettled } from '../lib/firstScreen'
import { __setFeaturePreviewLockKnownForTests } from '../utils/editionLocks'
import { SETUP_COMPLETE_KEY } from '../utils/setupComplete'
import { renderWithProviders } from './helpers'
import { LAZY_ROUTE_CHUNK } from './lazyRouteChunk'

vi.mock('../api/client', async (orig) => {
  const actual = await orig<typeof import('../api/client')>()
  const answers: Record<string, unknown> = {
    listApps: [], approvals: [], chatSlots: [], crons: { jobs: [] }, mobileConnectMethods: { methods: [] },
    sessionsUsage: { usage: null }, kirocrewConfig: { agent: {} }, system: {}, status: { version: '1.0.0' },
    notifications: { notifications: [] }, listInstances: { instances: [], warm_set_cap: 5 },
    listRegistry: { apps: [], categoryOrder: [], editorialSections: [] }, themes: { themes: [] },
    themeBoot: { mode: '', color: '', onboarded: true, import_onboarded: true },
  }
  const api = new Proxy({} as Record<string, unknown>, {
    get: (_target, name: string) => name === 'then' ? undefined
      : () => Promise.resolve(structuredClone(name in answers ? answers[name] : {})),
  })
  return { ...actual, api, isAuthBannerShown: () => false }
})
vi.mock('../hooks/useWebSocket', () => {
  const value = { subscribeLogs: () => {}, subscribeSubagents: () => {}, forceReconnect: () => {} }
  return { useWebSocket: () => value }
})
vi.mock('../hooks/useAgents', () => ({ useAgents: () => ({ agents: [{ name: 'kirocrew' }], defaultAgent: 'kirocrew' }) }))
vi.mock('../providers/context', () => ({ useProvider: () => ({ id: 'acp' }) }))
vi.mock('../pages/SchedulePage', () => ({ default: () => <div data-testid="schedule-page" /> }))
vi.mock('../pages/ChatPage', () => ({
  default: function Chat() {
    const navigate = useNavigate()
    return <button data-testid="chat-page" onClick={() => navigate('/schedule')}>Schedule</button>
  },
}))

const page = window as Window & { __mcFirstChat?: EarlyChat; __mcShortList?: Promise<Response> }

beforeEach(() => {
  localStorage.setItem('mc-onboarded', '1')
  localStorage.setItem(SETUP_COMPLETE_KEY, '1')
  __setFeaturePreviewLockKnownForTests(true)
  vi.stubGlobal('fetch', vi.fn(async () => new Response('{}', { status: 200, headers: { 'content-type': 'application/json' } })))
  window.history.replaceState(null, '', '/chat')
})
afterEach(() => {
  vi.unstubAllGlobals()
  localStorage.clear()
  delete page.__mcShortList
  delete page.__mcFirstChat
  window.history.replaceState(null, '', '/')
})

it('a page opened in the place of the first chat does not wait for that chat', async () => {
  // The gateway is still loading itself, and the chat has no answer yet.
  page.__mcShortList = Promise.resolve(new Response('{}', { headers: { 'X-Crew-Start': '1' } }))
  page.__mcFirstChat = { key: 'chat-1', query: '', answer: new Promise(() => {}) }
  beginFirstScreen()
  await act(async () => { renderWithProviders(<App />, { route: '/chat' }) })
  const chat = await screen.findByTestId('chat-page', undefined, LAZY_ROUTE_CHUNK)
  expect(firstScreenOver()).toBe(false)

  await act(async () => { chat.click() })
  await screen.findByTestId('schedule-page', undefined, LAZY_ROUTE_CHUNK)
  // The gateway answers nothing but the first screen yet, so the page waits for its socket.
  expect(firstScreenOver()).toBe(false)
  act(() => noteSocketSettled())
  expect(firstScreenOver()).toBe(true)
})
