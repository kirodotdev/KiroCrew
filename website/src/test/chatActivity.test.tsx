/**
 * `useChatActivity` (App Kit seam level 125): the state of a chat the app may launch, from
 * the session list the socket brings, and `'idle'` for every other key.
 */
import React from 'react'
import { readFileSync } from 'node:fs'
import path from 'node:path'
import { act, renderHook, waitFor } from '@testing-library/react'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { Provider } from 'react-redux'
import { AppApiProvider, useChatActivity } from '../app-sdk'
import { CORE_KEY_PREFIXES, mayLaunchChat } from '../app-sdk/chatActivity'
import { queryClient } from '../api/queryClient'
import { store } from '../store'
import { sseSlots } from '../store/dashboardSlice'
import type { ChatSlot } from '../types'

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

  it('says nothing of a chat the app may not launch', () => {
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

describe('mayLaunchChat', () => {
  it.each([
    ['its own key', [app('notes', LAUNCH)], 'notes', true],
    ['a key under its prefix', [app('notes', LAUNCH)], 'notes-42', true],
    ['its name without ownKey', [app('notes', { keyPrefix: 'notes-', agents: ['notes'] })], 'notes', false],
    ['an own key that is not its name', [app('notes', { keyPrefix: 'mail-', agents: ['notes'], ownKey: true })], 'mail', false],
    ['the bare prefix', [app('notes', LAUNCH)], 'notes-', false],
    ['no declaration', [app('notes')], 'notes', false],
    ['a prefix of the gateway\'s own keys', [app('notes', { keyPrefix: 'chat-', agents: ['notes'] })], 'chat-1', false],
    ['a prefix that starts one of them', [app('notes', { keyPrefix: 'task-', agents: ['notes'] })], 'task-review-1', false],
    ['a prefix that is none', [app('notes', { keyPrefix: 'n', agents: ['notes'] })], 'notes', false],
    ['another app with an overlapping prefix', [app('notes', LAUNCH), app('pad', { keyPrefix: 'notes-pad-', agents: ['pad'] }, false)], 'notes', false],
    ['an app that is not installed', [app('other', LAUNCH)], 'notes', false],
  ] as const)('%s', (_, apps, key, expected) => {
    expect(mayLaunchChat(apps, 'notes', key)).toBe(expected)
  })

  it('keeps the gateway\'s list of its own key prefixes', () => {
    const source = readFileSync(path.resolve(__dirname, '../../../src/kiro_crew/apps/chat_launch.py'), 'utf8')
    const line = /^CORE_KEY_PREFIXES = \((.*)\)$/m.exec(source)?.[1] ?? ''
    expect([...line.matchAll(/"([^"]+)"/g)].map(m => m[1])).toEqual([...CORE_KEY_PREFIXES])
  })
})
