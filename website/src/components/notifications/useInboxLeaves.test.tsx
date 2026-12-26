/**
 * Every Open chat of the bell's inbox goes where the chat is drawn, by the
 * detail panel's own rule (`chatPlace`): a Bot's DM thread on the Members page,
 * a Bot's own session and an ordinary chat on /chat, a closed chat reopened
 * from its saved transcript.
 */
import { describe, expect, it, onTestFinished, vi } from 'vitest'
import { act, render, renderHook } from '@testing-library/react'
import { Provider } from 'react-redux'
import { MemoryRouter, useLocation, useNavigate } from 'react-router-dom'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import type { ReactNode } from 'react'
import { createTestStore } from '../../test/helpers'
import { sseSlots } from '../../store/dashboardSlice'
import * as chatSlice from '../../store/chatSlice'
import type { ChatSlot, Notification } from '../../types'
import { NavigationLeaveGuardProvider, useRegisterNavigationLeaveGuard } from '../NavigationLeaveGuard'
import { useInboxLeaves } from './useInboxLeaves'

const BOT_DM: ChatSlot = { key: 'member-notifbot.memory-member-notifbot-1', mode: 'member', agent: 'notifbot', messages: 2, running: false }
const BOT_SESSION: ChatSlot = { key: 'chat-9-100', mate_root: BOT_DM.key, messages: 1, running: false } as ChatSlot
const PLAIN: ChatSlot = { key: 'chat-1-100', messages: 1, running: false }

/** `mayLeave` is the answer of the page on screen, asked at every exit. */
function setup(mayLeave: (go?: () => void) => boolean = () => true, at = '/settings') {
  const store = createTestStore()
  store.dispatch(sseSlots([BOT_DM, BOT_SESSION, PLAIN]))
  const wrapper = ({ children }: { children: ReactNode }) => <QueryClientProvider client={new QueryClient()}><Provider store={store}>
    <MemoryRouter initialEntries={[at]}><NavigationLeaveGuardProvider>{children}</NavigationLeaveGuardProvider></MemoryRouter></Provider></QueryClientProvider>
  return { store, ...renderHook(() => {
    useRegisterNavigationLeaveGuard(mayLeave)
    return { leaves: useInboxLeaves(() => {}), location: useLocation(), navigate: useNavigate() }
  }, { wrapper }) }
}

describe('useInboxLeaves: Open chat goes where the chat is drawn', () => {
  it.each([
    ["a Bot's DM thread", BOT_DM.key, undefined, '/members?member=notifbot'],
    ["a closed Bot thread's note", 'member-notifbot.memory-member-notifbot-0', { kind: 'agent', title: 't', body: '', ts: '1', member: { slug: 'notifbot', name: 'notifbot' } } as Notification, '/members?member=notifbot'],
  ])('%s', async (_name, slot, note, path) => {
    const { result } = setup()
    await act(async () => { await result.current.leaves.onOpenChat(slot, note) })
    expect(result.current.location.pathname + result.current.location.search).toBe(path)
  })

  // A chat page already on screen follows its open chat, not a `?sid=` pushed at it.
  it.each([["a Bot's own session", BOT_SESSION.key], ['an ordinary chat', PLAIN.key]])('%s is switched to by a gesture', async (_name, slot) => {
    const switched = vi.spyOn(chatSlice, 'switchSlot')
    onTestFinished(() => { vi.restoreAllMocks() })
    const { result, store } = setup()
    await act(async () => { await result.current.leaves.onOpenChat(slot) })
    expect(switched).toHaveBeenCalledExactlyOnceWith({ key: slot, announceOnMissing: true, gesture: true })
    expect(store.getState().chat.activeSlot).toBe(slot)
    expect(result.current.location.pathname).toBe('/chat')
  })

  it("a closed ordinary chat's note is reopened from its saved transcript", async () => {
    const resume = vi.spyOn(chatSlice, 'resumeFromHistory')
    const { result } = setup()
    const note = { kind: 'agent', title: 'Done', body: '', ts: '2', slot: 'chat-gone' } as Notification
    await act(async () => { await result.current.leaves.onOpenChat('chat-gone', note) })
    expect(resume).toHaveBeenCalledWith({ key: 'dashboard:chat-gone', slot: 'chat-gone', title: '' })
    expect(result.current.location.pathname).toBe('/chat')
  })

  const reopening = () => {
    let reopened: () => void = () => {}
    vi.spyOn(chatSlice, 'resumeFromHistory').mockReturnValue((() => ({ unwrap: () => new Promise<void>(resolve => { reopened = resolve }) })) as never)
    onTestFinished(() => { vi.restoreAllMocks() })
    return () => reopened()
  }

  it('stays where the person went while the chat was being reopened', async () => {
    const reopened = reopening()
    const { result } = setup(() => true, '/chat')
    act(() => { void result.current.leaves.onOpenChat('chat-gone', { kind: 'agent', title: 'Done', body: '', ts: '2', slot: 'chat-gone' }) })
    act(() => { void result.current.navigate('/settings') })
    await act(async () => { reopened() })
    expect(result.current.location.pathname).toBe('/settings')
  })

  it('leaves the person on the page they went to once the page that held the list is gone', async () => {
    const reopened = reopening()
    let leaves: ReturnType<typeof useInboxLeaves>
    let go: ReturnType<typeof useNavigate>
    let at = ''
    const List = () => { leaves = useInboxLeaves(() => {}); return null }
    const Page = () => { go = useNavigate(); at = useLocation().pathname; return at === '/notifications' ? <List /> : null }
    render(<QueryClientProvider client={new QueryClient()}><Provider store={createTestStore()}><MemoryRouter initialEntries={['/notifications']}>
      <NavigationLeaveGuardProvider><Page /></NavigationLeaveGuardProvider></MemoryRouter></Provider></QueryClientProvider>)
    act(() => { void leaves.onOpenChat('chat-gone', { kind: 'agent', title: 'Done', body: '', ts: '2', slot: 'chat-gone' }) })
    act(() => { void go('/settings') })
    await act(async () => { reopened() })
    expect(at).toBe('/settings')
  })

  it('asks before leaving a draft made while the chat was being reopened', async () => {
    const reopened = reopening()
    let draft = false
    let discard: (() => void) | undefined
    const { result } = setup(go => { discard = go; return !draft })
    const note = { kind: 'agent', title: 'Done', body: '', ts: '2', slot: 'chat-gone' } as Notification
    act(() => { void result.current.leaves.onOpenChat('chat-gone', note) })
    draft = true
    await act(async () => { reopened() })
    expect(result.current.location.pathname).toBe('/settings')
    // The page's own dialog finishes the exit once the person gives the draft up.
    act(() => { discard?.() })
    expect(result.current.location.pathname).toBe('/chat')
  })
})
