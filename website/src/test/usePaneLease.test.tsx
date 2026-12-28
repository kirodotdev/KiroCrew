/**
 * usePaneLease on its own, for a contract the viewport cannot reach directly:
 * `invalidate` forgets the restore permission, so even a ping sent after the
 * give-up cannot revive the pane (the viewport sends none today).
 */
import { describe, it, expect, vi, afterEach } from 'vitest'
import { act, renderHook } from '@testing-library/react'
import { Provider } from 'react-redux'
import type { ReactNode } from 'react'
import { createTestStore } from './helpers'
import { usePaneLease } from '../components/usePaneLease'

afterEach(() => { vi.useRealTimers() })

describe('usePaneLease', () => {
  it('keeps one outstanding nonce when a pane floods ready announcements and never answers', () => {
    vi.useFakeTimers()
    const store = createTestStore({
      instances: { warm: { 'cd-1': { port: 7778, token: 'tok' } }, activeId: null, mru: ['cd-1'], unread: {}, ready: { 'cd-1': true } },
    })
    const win = { postMessage: vi.fn() }
    const el = document.createElement('iframe')
    Object.defineProperty(el, 'contentWindow', { value: win, configurable: true })
    const iframeRefs = { current: new Map([['cd-1', el]]) }
    const wrapper = ({ children }: { children: ReactNode }) => <Provider store={store}>{children}</Provider>
    const { result } = renderHook(() => usePaneLease({
      iframeRefs, activeId: null, paneTargetOrigin: () => 'http://localhost:7778', setTimedOut: () => {},
    }), { wrapper })
    const lease = result.current
    const pings = () => win.postMessage.mock.calls.map(c => c[0]).filter(m => m?.type === 'mc-embedded-ping')
    // A ready announcement during a pending deadline re-sends that same nonce,
    // so what must stay bounded is the number of distinct nonces.
    const nonces = () => new Set(pings().map(m => m.nonce))

    // 200 announcements inside one check deadline: one nonce.
    for (let i = 0; i < 200; i++) act(() => lease.ready('cd-1', true))
    expect(nonces().size).toBe(1)
    // The same holds for checks (activation, the periodic timer) while it is pending.
    for (let i = 0; i < 200; i++) act(() => lease.check('cd-1'))
    expect(nonces().size).toBe(1)
    // Across many deadlines, each new ping replaces the last nonce.
    for (let i = 0; i < 20; i++) {
      act(() => { vi.advanceTimersByTime(5_000) })
      for (let j = 0; j < 10; j++) act(() => lease.ready('cd-1', true))
    }
    const sent = pings()
    expect(nonces().size).toBeLessThanOrEqual(21)
    // An older nonce no longer counts: answering it leaves the pending deadline
    // in place, so the next announcement mints no new nonce.
    const distinct = nonces().size
    act(() => {
      lease.accept('cd-1', { type: 'mc-embedded-alive', nonce: sent[0].nonce }, win as unknown as MessageEventSource)
    })
    act(() => lease.ready('cd-1', true))
    expect(nonces().size).toBe(distinct)
  })

  it('invalidate drops the restore permission: a later answer does not revive the pane', () => {
    vi.useFakeTimers()
    const store = createTestStore({
      instances: { warm: { 'cd-1': { port: 7778, token: 'tok' } }, activeId: null, mru: ['cd-1'], unread: {}, ready: { 'cd-1': true } },
    })
    const win = { postMessage: vi.fn() }
    const el = document.createElement('iframe')
    Object.defineProperty(el, 'contentWindow', { value: win, configurable: true })
    const iframeRefs = { current: new Map([['cd-1', el]]) }
    const wrapper = ({ children }: { children: ReactNode }) => <Provider store={store}>{children}</Provider>
    const { result } = renderHook(() => usePaneLease({
      iframeRefs, activeId: null, paneTargetOrigin: () => 'http://localhost:7778', setTimedOut: () => {},
    }), { wrapper })
    const lease = result.current
    const lastNonce = () => win.postMessage.mock.calls.map(c => c[0]).filter(m => m?.type === 'mc-embedded-ping').at(-1)?.nonce
    const isReady = () => !!store.getState().instances.ready['cd-1']

    act(() => lease.ready('cd-1', true))
    act(() => lease.loaded('cd-1', el))
    act(() => { vi.advanceTimersByTime(15_000) })
    expect(isReady()).toBe(false) // the lease revoked it
    act(() => lease.invalidate('cd-1'))
    act(() => lease.check('cd-1'))
    act(() => { lease.accept('cd-1', { type: 'mc-embedded-alive', nonce: lastNonce() }, win as unknown as MessageEventSource) })
    expect(isReady()).toBe(false)
  })
})
