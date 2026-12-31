import './mockApiClient'
import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'
import { act, fireEvent, screen, waitFor } from '@testing-library/react'
import { Routes, Route, useLocation, useNavigate } from 'react-router-dom'
import { api } from '../api/client'
import AgentSwitchNoticeBanner from '../components/AgentSwitchNoticeBanner'
import { MOVE_UNDO_MS } from '../components/MoveUndoBar'
import { NavigationLeaveGuardProvider, useRegisterNavigationLeaveGuard } from '../components/NavigationLeaveGuard'
import { SHORTCUTS_ENABLED_KEY } from '../hooks/useKeyboardShortcuts'
import { closeSessionForUndo, undoClosedSession } from '../lib/closedSessionUndo'
import { hasRecentlyClosedSession, resetRecentlyClosedSessions, takeRecentlyClosedSession } from '../lib/recentlyClosedSessions'
import { createConnectedTestStore, createTestStore, renderWithProviders } from './helpers'
import { useAppSelector } from '../store'
import type { AppDispatch, RootState } from '../store'
import dashboardReducer, { addSlotOptimistic } from '../store/dashboardSlice'
import chatReducer, { deleteSlot, setAgentSwitchNotice } from '../store/chatSlice'

/**
 * After a user close the shell notice says "Session closed." and offers Undo,
 * which reopens THAT close through the ⌘⇧T path (`undoClosedSession`, the
 * History resume). Pinned: which closes get the notice, that a refused close
 * leaves no Undo, that Undo reopens only the close it names, that the leave
 * guard judges the page on screen when the reopen happens, the held expiry,
 * and when a stale offer goes.
 */

const chatInitialState = chatReducer(undefined, { type: '@@INIT' })
const slotA = { key: 'chat-a', history_key: 'dashboard:chat-a', title: 'Chat A', messages: 1, running: false }
const slotB = { key: 'chat-b', history_key: 'dashboard:chat-b', title: 'Chat B', messages: 1, running: false }
const neverOpen = () => false

beforeEach(() => {
  localStorage.clear()
  resetRecentlyClosedSessions()
  vi.mocked(api.chatSlotDetail).mockReset()
  vi.mocked(api.chatSlotDetail).mockResolvedValue({ messages: [], queue: [], has_more: false, total: 0 } as never)
  vi.mocked(api.deleteChatSlot).mockReset()
  vi.mocked(api.resumeChatSlot).mockReset()
})

afterEach(() => { vi.useRealTimers() })

function deferred<T>() {
  let resolve: (value: T) => void = () => {}
  let reject: (err: unknown) => void = () => {}
  const promise = new Promise<T>((res, rej) => { resolve = res; reject = rej })
  return { promise, resolve, reject }
}

function BannerFromStore() {
  const n = useAppSelector(s => s.chat.agentSwitchNotice)
  return n ? <AgentSwitchNoticeBanner notice={n} /> : null
}

function LocationProbe() {
  const navigate = useNavigate()
  return (
    <>
      <div data-testid="location">{useLocation().pathname}</div>
      <button data-testid="visit-settings" onClick={() => navigate('/settings')}>Settings</button>
    </>
  )
}

function DraftPage({ guard }: { guard: () => boolean }) {
  useRegisterNavigationLeaveGuard(guard)
  return null
}

function setup(slots = [slotA, slotB], { path = '/chat', connected = true, guard = () => true } = {}) {
  window.history.pushState(null, '', path)
  const store = (connected ? createConnectedTestStore : createTestStore)({
    dashboard: { ...dashboardReducer(undefined, { type: '@@init' }), slots, connected } as RootState['dashboard'],
    chat: { ...chatInitialState, activeSlot: slots[0]?.key ?? null },
  })
  renderWithProviders(
    <NavigationLeaveGuardProvider>
      <LocationProbe />
      <Routes>
        <Route path="/settings" element={<DraftPage guard={guard} />} />
        <Route path="*" element={null} />
      </Routes>
      <BannerFromStore />
    </NavigationLeaveGuardProvider>,
    { store, route: path },
  )
  const close = (key: string) => act(() => {
    closeSessionForUndo(store.dispatch as AppDispatch, store.getState as () => RootState, key)
  })
  const deps = {
    dispatch: store.dispatch as AppDispatch, getState: store.getState as () => RootState,
    guardedLeave: (perform: () => void) => perform(), navigate: () => {},
  }
  return { store, close, deps }
}

const undoButton = () => screen.getByTestId('agent-switch-notice-undo-close')

describe('Undo after closing a session', () => {
  it('shows "Session closed." with Undo and the reopen chord after a user close', async () => {
    vi.mocked(api.deleteChatSlot).mockResolvedValue({ ok: true } as never)
    const { store, close } = setup()
    close('chat-a')
    expect(store.getState().chat.agentSwitchNotice?.message).toBe('Session closed.')
    expect(store.getState().chat.agentSwitchNotice?.undoClose?.historyKey).toBe('dashboard:chat-a')
    expect(undoButton().textContent).toBe('Undo')
    expect(screen.getByTestId('agent-switch-notice-undo-chord').textContent).toMatch(/T$/)
  })

  it('says how many running background tasks the close stopped, and keeps Undo', async () => {
    vi.mocked(api.deleteChatSlot).mockResolvedValue({ ok: true, background_jobs_running: 2 } as never)
    const { store, close } = setup()
    close('chat-a')
    await waitFor(() => expect(screen.getByTestId('agent-switch-notice').textContent)
      .toContain('Session closed. 2 running background tasks stopped.'))
    expect(store.getState().chat.agentSwitchNotice?.undoClose?.key).toBe('chat-a')
    expect(undoButton()).toBeTruthy()
  })

  it('names each process the stopped tasks left running in a session of its own', async () => {
    vi.mocked(api.deleteChatSlot).mockResolvedValue({
      ok: true,
      background_jobs_running: 1,
      background_jobs_left_running: [{ pid: 4242, cmd: 'sleep' }],
    } as never)
    const { store, close } = setup()
    close('chat-a')
    await waitFor(() => expect(screen.getByTestId('agent-switch-notice').textContent)
      .toContain('still run: 4242 (sleep).'))
    expect(store.getState().chat.agentSwitchNotice?.undoClose?.key).toBe('chat-a')
  })

  it('says when the close could not check what its stopped tasks left', async () => {
    vi.mocked(api.deleteChatSlot).mockResolvedValue({
      ok: true,
      background_jobs_running: 1,
      background_jobs_left_unchecked: true,
    } as never)
    const { close } = setup()
    close('chat-a')
    await waitFor(() => expect(screen.getByTestId('agent-switch-notice').textContent)
      .toContain('could not check whether they left a process running'))
  })

  it('keeps named survivors and the omitted count alongside an unchecked session', async () => {
    vi.mocked(api.deleteChatSlot).mockResolvedValue({
      ok: true,
      background_jobs_running: 2,
      background_jobs_left_running: [{ pid: 4242, cmd: 'sleep' }],
      background_jobs_left_total: 4,
      background_jobs_left_unchecked: true,
    } as never)
    const { close } = setup()
    close('chat-a')
    await waitFor(() => {
      const text = screen.getByTestId('agent-switch-notice').textContent
      expect(text).toContain('still run: 4242 (sleep), +3.')
      expect(text).toContain('could not check the other tasks.')
      // One "Session closed." for both cases.
      expect(text?.split('Session closed.').length).toBe(2)
    })
    expect(undoButton()).toBeTruthy()
  })

  it('leaves a newer notice alone when the count arrives late', async () => {
    const closeA = deferred<unknown>()
    vi.mocked(api.deleteChatSlot).mockReturnValueOnce(closeA.promise as never).mockResolvedValue({ ok: true } as never)
    const { store, close } = setup()
    close('chat-a')
    close('chat-b')
    await act(async () => { closeA.resolve({ ok: true, background_jobs_running: 1 }) })
    await act(async () => { await new Promise(r => setTimeout(r, 0)) })
    expect(store.getState().chat.agentSwitchNotice).toMatchObject({ message: 'Session closed.', undoClose: { key: 'chat-b' } })
  })

  it('does not bring back a notice the user dismissed before the count arrived', async () => {
    const closing = deferred<unknown>()
    vi.mocked(api.deleteChatSlot).mockReturnValueOnce(closing.promise as never)
    const { store, close } = setup()
    close('chat-a')
    act(() => { store.dispatch(setAgentSwitchNotice(null)) })
    await act(async () => { closing.resolve({ ok: true, background_jobs_running: 1 }) })
    await act(async () => { await new Promise(r => setTimeout(r, 0)) })
    expect(store.getState().chat.agentSwitchNotice).toBeNull()
  })

  it('hides the chord while keyboard shortcuts are off', () => {
    localStorage.setItem(SHORTCUTS_ENABLED_KEY, '0')
    vi.mocked(api.deleteChatSlot).mockResolvedValue({ ok: true } as never)
    const { close } = setup()
    close('chat-a')
    expect(undoButton()).toBeTruthy()
    expect(screen.queryByTestId('agent-switch-notice-undo-chord')).toBeNull()
  })

  it('disables Undo while the gateway is offline', () => {
    vi.mocked(api.deleteChatSlot).mockResolvedValue({ ok: true } as never)
    const { close } = setup([slotA, slotB], { connected: false })
    close('chat-a')
    expect((undoButton() as HTMLButtonElement).disabled).toBe(true)
  })

  it.each(['/popout/chat/x', '/embed/chat'])('offers no Undo in a %s frame', path => {
    const { store } = setup([slotA, slotB], { path })
    act(() => {
      store.dispatch(setAgentSwitchNotice({ message: 'Session closed.', undoClose: { key: 'chat-a', historyKey: 'dashboard:chat-a', title: 'Chat A' } }))
    })
    expect(screen.getByTestId('agent-switch-notice')).toBeTruthy()
    expect(screen.queryByTestId('agent-switch-notice-undo-close')).toBeNull()
  })

  it('Undo reopens the closed session through the History resume and lands on /chat', async () => {
    vi.mocked(api.deleteChatSlot).mockResolvedValue({ ok: true } as never)
    vi.mocked(api.resumeChatSlot).mockResolvedValue({ ok: true, key: 'chat-a', messages: [] } as never)
    const { store, close } = setup()
    close('chat-a')
    await waitFor(() => expect(store.getState().dashboard.slots.some(s => s.key === 'chat-a')).toBe(false))
    fireEvent.click(undoButton())
    await waitFor(() => expect(api.resumeChatSlot).toHaveBeenCalledWith('dashboard:chat-a', 'Chat A'))
    expect(screen.getByTestId('location').textContent).toBe('/chat')
    expect(store.getState().chat.agentSwitchNotice).toBeNull()
    // The Undo consumed the close: ⌘⇧T has nothing left to reopen.
    expect(takeRecentlyClosedSession(neverOpen)).toBeNull()
  })

  it('shows nothing for a close the user did not make', async () => {
    vi.mocked(api.deleteChatSlot).mockResolvedValue({ ok: true } as never)
    const { store } = setup()
    await act(async () => { await store.dispatch(deleteSlot('chat-a')) })
    expect(store.getState().chat.agentSwitchNotice).toBeNull()
    expect(screen.queryByTestId('agent-switch-notice-undo-close')).toBeNull()
  })

  it('shows nothing for a session the chat page cannot reopen', async () => {
    vi.mocked(api.deleteChatSlot).mockResolvedValue({ ok: true } as never)
    const { store, close } = setup([{ ...slotA, surface: 'some-app-surface' } as typeof slotA, slotB])
    close('chat-a')
    expect(store.getState().chat.agentSwitchNotice).toBeNull()
  })

  it('withdraws an older Undo when a later close records nothing', () => {
    vi.mocked(api.deleteChatSlot).mockResolvedValue({ ok: true } as never)
    const { store, close } = setup([slotA, { ...slotB, surface: 'some-app-surface' } as typeof slotB])
    close('chat-a')
    expect(store.getState().chat.agentSwitchNotice?.undoClose?.key).toBe('chat-a')
    close('chat-b')
    expect(store.getState().chat.agentSwitchNotice).toBeNull()
    // The older close is still reopenable through ⌘⇧T.
    expect(takeRecentlyClosedSession(neverOpen)?.key).toBe('chat-a')
  })

  it('withdraws the Undo when the server refuses the close', async () => {
    vi.mocked(api.deleteChatSlot).mockRejectedValue(new Error('refused'))
    const { store, close } = setup()
    close('chat-a')
    await waitFor(() => expect(store.getState().chat.agentSwitchNotice?.undoClose).toBeUndefined())
    expect(screen.queryByTestId('agent-switch-notice-undo-close')).toBeNull()
    expect(hasRecentlyClosedSession(neverOpen)).toBe(false)
  })

  it("an older close refused late leaves the newer close's Undo", async () => {
    const closeA = deferred<unknown>()
    vi.mocked(api.deleteChatSlot).mockImplementation(((key: string) => (key === 'chat-a' ? closeA.promise : Promise.resolve({ ok: true }))) as never)
    const { store, close } = setup()
    close('chat-a')
    close('chat-b')
    await act(async () => { closeA.reject(new Error('refused')) })
    await waitFor(() => expect(hasRecentlyClosedSession(ref => ref.key === 'chat-b')).toBe(false))
    expect(store.getState().chat.agentSwitchNotice?.undoClose?.key).toBe('chat-b')
  })

  it('drops the offer once the session is open again another way', async () => {
    vi.mocked(api.deleteChatSlot).mockResolvedValue({ ok: true } as never)
    const { store, close } = setup()
    close('chat-a')
    await waitFor(() => expect(store.getState().dashboard.slots.some(s => s.key === 'chat-a')).toBe(false))
    // Reopened from History while the notice was still up.
    act(() => { store.dispatch(addSlotOptimistic(slotA)) })
    expect(store.getState().chat.agentSwitchNotice).toBeNull()
    expect(api.resumeChatSlot).not.toHaveBeenCalled()
  })

  it('a newer close replaces the notice, and its Undo reopens the newer session', async () => {
    vi.mocked(api.deleteChatSlot).mockResolvedValue({ ok: true } as never)
    vi.mocked(api.resumeChatSlot).mockResolvedValue({ ok: true, key: 'chat-b', messages: [] } as never)
    const { store, close } = setup()
    close('chat-a')
    const first = store.getState().chat.agentSwitchNotice
    close('chat-b')
    const second = store.getState().chat.agentSwitchNotice
    expect(second).not.toBe(first)
    expect(second?.undoClose?.key).toBe('chat-b')
    expect(screen.getAllByTestId('agent-switch-notice-undo-close')).toHaveLength(1)
    fireEvent.click(undoButton())
    await waitFor(() => expect(api.resumeChatSlot).toHaveBeenCalledWith('dashboard:chat-b', 'Chat B'))
    expect(api.resumeChatSlot).toHaveBeenCalledTimes(1)
    // The older close stays on the stack for ⌘⇧T.
    expect(takeRecentlyClosedSession(neverOpen)?.key).toBe('chat-a')
  })

  it("a newer close's Undo does not wait on an older close's pending reopen", async () => {
    const closeA = deferred<unknown>()
    vi.mocked(api.deleteChatSlot).mockImplementation(((key: string) => (key === 'chat-a' ? closeA.promise : Promise.resolve({ ok: true }))) as never)
    vi.mocked(api.resumeChatSlot).mockResolvedValue({ ok: true, key: 'chat-b', messages: [] } as never)
    const { close } = setup()
    close('chat-a')
    fireEvent.click(undoButton())
    expect(undoButton().getAttribute('aria-disabled')).toBe('true')
    close('chat-b')
    expect(undoButton().getAttribute('aria-disabled')).toBeNull()
    fireEvent.click(undoButton())
    await waitFor(() => expect(api.resumeChatSlot).toHaveBeenCalledWith('dashboard:chat-b', 'Chat B'))
  })

  it('Undo reopens only the close it names, never an older one', async () => {
    vi.mocked(api.deleteChatSlot).mockResolvedValue({ ok: true } as never)
    const { store, close, deps } = setup()
    close('chat-a')
    close('chat-b')
    const refB = store.getState().chat.agentSwitchNotice!.undoClose!
    // ⌘⇧T took B; its resume has not shown the slot yet.
    expect(takeRecentlyClosedSession(neverOpen)).toBe(refB)
    await expect(undoClosedSession(deps, refB)).resolves.toBe('nothing')
    expect(api.resumeChatSlot).not.toHaveBeenCalled()
    expect(takeRecentlyClosedSession(neverOpen)?.key).toBe('chat-a')
  })

  it('Undo of a close refused after the click reopens nothing, not the older close', async () => {
    const closeB = deferred<unknown>()
    vi.mocked(api.deleteChatSlot).mockImplementation(((key: string) => (key === 'chat-b' ? closeB.promise : Promise.resolve({ ok: true }))) as never)
    const { store, close, deps } = setup()
    close('chat-a')
    close('chat-b')
    const undone = undoClosedSession(deps, store.getState().chat.agentSwitchNotice!.undoClose!)
    await act(async () => { closeB.reject(new Error('refused')) })
    await expect(undone).resolves.toBe('nothing')
    expect(api.resumeChatSlot).not.toHaveBeenCalled()
    expect(takeRecentlyClosedSession(neverOpen)?.key).toBe('chat-a')
  })

  it('says there is nothing to reopen and keeps focus in the notice when the close is gone', async () => {
    vi.mocked(api.deleteChatSlot).mockResolvedValue({ ok: true } as never)
    const { store, close } = setup()
    close('chat-a')
    takeRecentlyClosedSession(neverOpen)
    act(() => { undoButton().focus() })
    fireEvent.click(undoButton())
    await waitFor(() => expect(store.getState().chat.agentSwitchNotice?.message).toBe('No recently closed sessions.'))
    expect(document.activeElement?.getAttribute('aria-label')).toBe('Dismiss')
    expect(api.resumeChatSlot).not.toHaveBeenCalled()
  })

  it('an Undo dismissed while its close is pending still reopens once the page confirms its discard', async () => {
    const closeA = deferred<unknown>()
    vi.mocked(api.deleteChatSlot).mockReturnValue(closeA.promise as never)
    vi.mocked(api.resumeChatSlot).mockResolvedValue({ ok: true, key: 'chat-a', messages: [] } as never)
    let confirmDiscard: (() => void) | undefined
    const guard = vi.fn((resume?: () => void) => { confirmDiscard = resume; return false })
    const { store, close } = setup([slotA, slotB], { guard })
    close('chat-a')
    fireEvent.click(undoButton())
    act(() => { screen.getByTestId('visit-settings').click() })
    act(() => { store.dispatch(setAgentSwitchNotice(null)) })
    await act(async () => { closeA.resolve({ ok: true }) })
    await waitFor(() => expect(guard).toHaveBeenCalledTimes(1))
    expect(api.resumeChatSlot).not.toHaveBeenCalled()
    act(() => { confirmDiscard?.() })
    await waitFor(() => expect(api.resumeChatSlot).toHaveBeenCalledWith('dashboard:chat-a', 'Chat A'))
  })

  it("an older Undo that finds nothing does not write over a newer notice the user dismissed", async () => {
    const closeA = deferred<unknown>()
    vi.mocked(api.deleteChatSlot).mockImplementation(((key: string) => (key === 'chat-a' ? closeA.promise : Promise.resolve({ ok: true }))) as never)
    const { store, close } = setup()
    close('chat-a')
    fireEvent.click(undoButton())
    close('chat-b')
    act(() => { store.dispatch(setAgentSwitchNotice(null)) })
    await act(async () => { closeA.reject(new Error('refused')) })
    // A's refusal has dropped its record: only B is left.
    await waitFor(() => expect(hasRecentlyClosedSession(ref => ref.key === 'chat-b')).toBe(false))
    await act(async () => { await new Promise(r => setTimeout(r, 0)) })
    expect(store.getState().chat.agentSwitchNotice).toBeNull()
    expect(takeRecentlyClosedSession(neverOpen)?.key).toBe('chat-b')
  })

  it('asks the leave guard of the page on screen when the pending close settles', async () => {
    const closeA = deferred<unknown>()
    vi.mocked(api.deleteChatSlot).mockReturnValue(closeA.promise as never)
    const guard = vi.fn(() => false)
    const { store, close } = setup([slotA, slotB], { guard })
    close('chat-a')
    fireEvent.click(undoButton())
    act(() => { screen.getByTestId('visit-settings').click() })
    expect(screen.getByTestId('location').textContent).toBe('/settings')
    await act(async () => { closeA.resolve({ ok: true }) })
    await waitFor(() => expect(guard).toHaveBeenCalledTimes(1))
    expect(api.resumeChatSlot).not.toHaveBeenCalled()
    expect(screen.getByTestId('location').textContent).toBe('/settings')
    // A declined ask keeps the offer and the close.
    expect(store.getState().chat.agentSwitchNotice?.undoClose?.key).toBe('chat-a')
    expect(takeRecentlyClosedSession(neverOpen)?.key).toBe('chat-a')
  })
})

describe('Undo notice expiry', () => {
  it('expires after the undo window', () => {
    vi.useFakeTimers()
    vi.mocked(api.deleteChatSlot).mockReturnValue(new Promise(() => {}) as never)
    const { store, close } = setup()
    close('chat-a')
    act(() => { vi.advanceTimersByTime(MOVE_UNDO_MS - 1) })
    expect(store.getState().chat.agentSwitchNotice?.undoClose?.key).toBe('chat-a')
    act(() => { vi.advanceTimersByTime(1) })
    expect(store.getState().chat.agentSwitchNotice).toBeNull()
  })

  it('holds while Undo has focus and expires after blur', () => {
    vi.useFakeTimers()
    vi.mocked(api.deleteChatSlot).mockReturnValue(new Promise(() => {}) as never)
    const { store, close } = setup()
    close('chat-a')
    act(() => { undoButton().focus() })
    act(() => { vi.advanceTimersByTime(MOVE_UNDO_MS * 3) })
    expect(store.getState().chat.agentSwitchNotice?.undoClose?.key).toBe('chat-a')
    act(() => { undoButton().blur() })
    act(() => { vi.advanceTimersByTime(MOVE_UNDO_MS) })
    expect(store.getState().chat.agentSwitchNotice).toBeNull()
  })

  it('holds while the pointer is over the notice', () => {
    vi.useFakeTimers()
    vi.mocked(api.deleteChatSlot).mockReturnValue(new Promise(() => {}) as never)
    const { store, close } = setup()
    close('chat-a')
    fireEvent.mouseEnter(screen.getByTestId('agent-switch-notice'))
    act(() => { vi.advanceTimersByTime(MOVE_UNDO_MS * 3) })
    expect(store.getState().chat.agentSwitchNotice?.undoClose?.key).toBe('chat-a')
    fireEvent.mouseLeave(screen.getByTestId('agent-switch-notice'))
    act(() => { vi.advanceTimersByTime(MOVE_UNDO_MS) })
    expect(store.getState().chat.agentSwitchNotice).toBeNull()
  })
})
