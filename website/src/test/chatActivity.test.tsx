/**
 * `useChatActivity` (App Kit seam level 125): the state of a chat the app's declaration covers, from
 * the session list the socket brings, and `'idle'` for every other key.
 */
import React from 'react'
import { act, renderHook, waitFor } from '@testing-library/react'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { Provider } from 'react-redux'
import { AppApiProvider, useChatActivity } from '../app-sdk'
import { coversChat, selectChatActivity } from '../app-sdk/chatActivityState'
import { queryClient } from '../api/queryClient'
import { inferLane } from '../pages/chat/sessionLane'
import { store, type RootState } from '../store'
import { sseSlots } from '../store/dashboardSlice'
import type { ChatSlot, SubagentActivity } from '../types'

const LAUNCH = { keyPrefix: 'notes-', agents: ['notes'], ownKey: true }
const app = (name: string, chatLaunch?: unknown, enabled = true) => ({ name, enabled, manifest: { permissions: { chatLaunch } } })
const slot = (over: Partial<ChatSlot> = {}): ChatSlot => ({ key: 'notes', messages: 2, running: false, ...over })

const wrapper = ({ children }: { children: React.ReactNode }) => (
  <Provider store={store}>
    <AppApiProvider appName="notes" appVersion="1" allowedApiPaths={[]} allowedEvents={[]}
      subscribeFn={() => () => {}} navigateFn={() => {}} notifyFn={() => {}} active>
      {children}
    </AppApiProvider>
  </Provider>
)
const activity = (key = 'notes') => renderHook(() => useChatActivity(key), { wrapper }).result
const list = (...rows: ChatSlot[]) => act(() => { store.dispatch(sseSlots(rows)) })

beforeEach(() => {
  vi.stubGlobal('fetch', vi.fn(async () => { throw new Error('the hook sends nothing') }))
  queryClient.setQueryData(['apps'], [app('notes', LAUNCH), app('other')])
  store.dispatch(sseSlots([slot()]))
})
afterEach(() => { vi.unstubAllGlobals(); queryClient.clear() })

describe('useChatActivity', () => {
  it.each([
    ['running', { running: true }],
    ['approval', { running: true, pending_approval: true }],
    ['question', { running: true, needs_input: true }],
    ['question', { running: true, needs_full_chat: true }],
    ['failed', { interrupted: true }],
    ['idle', { waiting_for_input: true }],
  ] as const)('reads %s from %o', async (expected, over) => {
    list(slot(over))
    const result = activity()
    await waitFor(() => expect(result.current).toBe(expected))
  })

  it('is right for a page opened in the middle of a turn, and follows the list', async () => {
    list(slot({ running: true }))
    const result = activity()
    expect(result.current).toBe('running')
    list(slot({ running: true, pending_approval: true }))
    expect(result.current).toBe('approval')
    list(slot())
    expect(result.current).toBe('idle')
    expect(fetch).not.toHaveBeenCalled()
  })

  it('says nothing of a chat its declaration does not cover', () => {
    const busy = { running: true, pending_approval: true }
    list(slot(busy), slot({ ...busy, key: 'chat-1' }), slot({ ...busy, key: 'others' }), slot({ ...busy, key: 'notes-1', app: 'notes' }), slot({ ...busy, key: 'notes-2', mode: 'member' }))
    expect(activity('chat-1').current).toBe('idle')
    expect(activity('others').current).toBe('idle')
    expect(activity('notes-1').current).toBe('idle')
    expect(activity('notes-2').current).toBe('idle')
    expect(activity().current).toBe('approval')
  })

  // The gateway leaves a chat a teammate may not see out of their list.
  it('says idle for a chat that is not in this person\'s list', () => {
    list(slot({ key: 'chat-2', running: true }))
    expect(activity().current).toBe('idle')
  })

  it('stops when the app is turned off', async () => {
    list(slot({ running: true }))
    const result = activity()
    expect(result.current).toBe('running')
    act(() => { queryClient.setQueryData(['apps'], [app('notes', LAUNCH, false)]) })
    await waitFor(() => expect(result.current).toBe('idle'))
  })
})

/** The store with one agent the chat started, in *status*. */
const withAgent = (agent: Partial<SubagentActivity>): RootState => {
  const state = store.getState()
  return { ...state, chat: { ...state.chat, slotActivity: { ...state.chat.slotActivity, notes: { toolLog: [], subagents: { a: { id: 'a', ...agent } } } as never } } }
}

describe('the state is the one the session list shows', () => {
  const read = (over: Partial<ChatSlot>) => { list(slot(over)); return selectChatActivity(store.getState(), 'notes') }

  it('a question an MCP server asks is no approval, though it holds one open', () => {
    expect(read({ running: true, pending_approval: true, needs_full_chat: true })).toBe('question')
  })

  it('an agent the chat started waits for an approval', () => {
    list(slot({ running: true }))
    expect(selectChatActivity(withAgent({ status: 'pending', approval_id: 'x' }), 'notes')).toBe('approval')
    expect(selectChatActivity(withAgent({ status: 'running' }), 'notes')).toBe('running')
  })

  it('a reply that offers choices waits for one, and not once a turn runs', () => {
    expect(read({ has_options: true, options: ['Yes', 'No'] })).toBe('question')
    expect(read({ has_options: true, options: ['Yes', 'No'], running: true })).toBe('running')
  })

  it('a turn that waits to be admitted does not run yet', () => {
    expect(read({ running: true, admission_queued: true })).toBe('idle')
  })

  it('newer work ends a failure', () => {
    expect(read({ interrupted: true, subagents_running: true })).toBe('running')
    expect(read({ interrupted: true, needs_input: true })).toBe('question')
  })

  it.each<Partial<ChatSlot>>([
    {}, { running: true }, { pending_approval: true }, { needs_input: true }, { has_options: true, options: ['Yes'] }, { interrupted: true },
    { running: true, admission_queued: true }, { subagents_running: true }, { interrupted: true, running: true }, { queue_depth: 1 }, { waiting_for_input: true },
  ])('and lands with the list for %o', over => {
    const of = { needs_approval: ['approval'], waiting: ['question', 'failed'], working: ['running', 'idle'], idle: ['idle'] }
    expect(of[inferLane(slot(over))]).toContain(read(over))
  })
})

describe('coversChat', () => {
  it.each([
    ['its own key', [app('notes', LAUNCH)], 'notes', true],
    ['a key under its prefix', [app('notes', LAUNCH)], 'notes-42', true],
    ['its name without ownKey', [app('notes', { keyPrefix: 'notes-', agents: ['notes'] })], 'notes', false],
    ['an own key that is not its name', [app('notes', { keyPrefix: 'mail-', agents: ['notes'], ownKey: true })], 'mail', false],
    ['the bare prefix', [app('notes', LAUNCH)], 'notes-', false],
    ['no declaration', [app('notes')], 'notes', false],
    ['another app with an overlapping prefix, on or off', [app('notes', LAUNCH), app('pad', { keyPrefix: 'notes-pad-', agents: ['pad'] }, false)], 'notes-pad-1', false],
    ['a declaration with no agent', [app('notes', { keyPrefix: 'notes-', agents: [] })], 'notes-1', false],
    ['an app that is not installed', [app('other', LAUNCH)], 'notes', false],
  ] as const)('%s', (_, apps, key, expected) => {
    expect(coversChat(apps, 'notes', key)).toBe(expected)
  })
})
