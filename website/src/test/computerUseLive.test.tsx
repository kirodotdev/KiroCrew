import { describe, it, expect, beforeEach, afterEach, vi } from 'vitest'
import { act, renderHook, screen } from '@testing-library/react'
import { createElement } from 'react'
import { Provider } from 'react-redux'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import '../i18n/all'

import ComputerUseLiveView, { panelCaption } from '../components/ComputerUseLiveView'
import { api } from '../api/client'
import { encodeLiveFrame } from '../live/liveFrame'
import {
  COMPUTER_USE_LIVE_REASONS,
  ComputerUseLiveStore,
  computerUseLiveStore,
  type ComputerUseLiveStatus,
  type ComputerUseLiveView as LiveViewState,
} from '../hooks/useComputerUseLive'
import { optimisticConfig } from '../pages/settings/ComputerUsePanel'
import type { ComputerUseConfigData } from '../api/client'
import { createBrowserAndComputerUseEndpoints } from '../api/client/browserAndComputerUse'
import type { ClientTransport } from '../api/client/transport'
import { TAB_ID } from '../api/tabId'
import { fmtTimeNumeric } from '../i18n/format'
import { useWebSocket } from '../hooks/useWebSocket'
import { createTestStore, renderWithProviders } from './helpers'

/**
 * The owner's live view of the driven window: the socket store, the panel's
 * visibility posts and heartbeats, painting and acks, the footer's closed set of
 * reasons, the settings save that keeps the frame rate, and what `useWebSocket`
 * tells the store about each socket (a close drops what it said, an open lets a
 * later socket ask every watching panel to join again).
 */

const RELAY_KEY = 'dashboard:s1'
const LIVE_KEY = 's1'

const liveFrame = (seq: number, over: Record<string, unknown> = {}) =>
  encodeLiveFrame(
    { type: 'computer_use_live_frame', session_key: LIVE_KEY, stream: 'st1', seq, w: 640, h: 400, app: 'TextEdit', ...over },
    new Uint8Array([0xff, 0xd8, seq]),
  )

function pushRelayFrame(sessionKey = RELAY_KEY, app?: string) {
  window.dispatchEvent(
    new CustomEvent('kirocrew-computer-use-frame', { detail: { data: 'QUJD', format: 'jpeg', session_key: sessionKey, app } }),
  )
}

let ctx: { drawImage: ReturnType<typeof vi.fn> }
let visibility: ReturnType<typeof vi.fn>
let ack: ReturnType<typeof vi.fn>

beforeEach(() => {
  localStorage.clear()
  computerUseLiveStore.__resetForTests()
  ctx = { drawImage: vi.fn() }
  vi.spyOn(HTMLCanvasElement.prototype, 'getContext').mockReturnValue(ctx as unknown as CanvasRenderingContext2D)
  vi.stubGlobal('createImageBitmap', vi.fn(async () => ({ close: vi.fn() })))
  visibility = vi.fn(async (_key: string, visible: boolean) => ({ ok: true, session_key: LIVE_KEY, visible, heartbeat_s: 10 }))
  ack = vi.fn(async () => ({ ok: true, acked: true }))
  vi.spyOn(api, 'computerUseLiveVisibility').mockImplementation(visibility as typeof api.computerUseLiveVisibility)
  vi.spyOn(api, 'computerUseLiveAck').mockImplementation(ack as typeof api.computerUseLiveAck)
})
afterEach(() => {
  computerUseLiveStore.__resetForTests()
  vi.unstubAllGlobals()
  vi.restoreAllMocks()
  vi.useRealTimers()
})

const settle = () => act(async () => { for (let i = 0; i < 20; i += 1) await Promise.resolve() })
const dot = () => screen.getByTestId('cu-live-dot')
const canvasHidden = () => (screen.getByTestId('cu-live-canvas') as HTMLCanvasElement).className.includes('hidden')
const at = (seconds: number) => Date.UTC(2026, 0, 1, 9, 0, seconds)

/** Relay a screenshot at 9:00:00, then paint one live frame at 9:00:30. */
async function paintOneLiveFrame(now: ReturnType<typeof vi.spyOn>) {
  now.mockReturnValue(at(0))
  await act(async () => { pushRelayFrame() })
  await settle()
  now.mockReturnValue(at(30))
  await act(async () => { computerUseLiveStore.applyBinary(liveFrame(1)) })
  await settle()
}

/** Hold every `visible: true` answer from now on; the returned function sends them
 *  (naming the key without its `dashboard:` prefix) and answers at once again. */
function holdAnswers() {
  const base = visibility.getMockImplementation()!
  const held: Array<() => void> = []
  visibility.mockImplementation((key: string, visible: boolean) => visible
    ? new Promise(resolve => {
      held.push(() => resolve({ ok: true, session_key: key.replace('dashboard:', ''), visible, heartbeat_s: 10 }))
    })
    : base(key, visible))
  return async () => {
    visibility.mockImplementation(base)
    await act(async () => { for (const send of held.splice(0)) send() })
    await settle()
  }
}

const minimize = () => screen.getByLabelText('Minimize live desktop view to corner').click()
const reopen = () => screen.getByLabelText('Show live desktop view').click()
async function setTabHidden(hidden: boolean) {
  vi.spyOn(document, 'visibilityState', 'get').mockReturnValue(hidden ? 'hidden' : 'visible')
  await act(async () => { document.dispatchEvent(new Event('visibilitychange')) })
  await settle()
}

describe('the socket store', () => {
  it('takes only its own frame type, so a browser frame falls through to the browser card', () => {
    const store = new ComputerUseLiveStore()
    const seen = vi.fn()
    store.subscribeFrames(LIVE_KEY, seen)
    expect(store.applyBinary(liveFrame(1, { type: 'browser_frame' }))).toBe(false)
    expect(seen).not.toHaveBeenCalled()
    expect(store.applyBinary(liveFrame(1))).toBe(true)
    expect(seen).toHaveBeenCalledTimes(1)
    expect(seen.mock.calls[0][0].header).toMatchObject({ session_key: LIVE_KEY, stream: 'st1', seq: 1 })
  })

  it('reads an app only as a string, and still hands on a frame that names none', () => {
    const store = new ComputerUseLiveStore()
    const seen = vi.fn()
    store.subscribeFrames(LIVE_KEY, seen)
    const apps = ['TextEdit', 42, null, ['TextEdit'], undefined]
    apps.forEach((app, i) => expect(store.applyBinary(liveFrame(i + 1, { app })), String(app)).toBe(true))
    expect(seen.mock.calls.map(([frame]) => frame.app)).toEqual(['TextEdit', '', '', '', ''])
  })

  it('reads a frame as its stream being live, also when the state event was lost', () => {
    const store = new ComputerUseLiveStore()
    store.applyBinary(liveFrame(1))
    expect(store.status(LIVE_KEY)).toEqual({ stream: 'st1', state: 'live', reason: null })
  })

  it('keeps a reason only from the closed set and drops a malformed event whole', () => {
    const store = new ComputerUseLiveStore()
    store.applyEvent({ session_key: LIVE_KEY, stream: 'st1', state: 'paused', reason: 'secure_field' })
    expect(store.status(LIVE_KEY)?.reason).toBe('secure_field')
    store.applyEvent({ session_key: LIVE_KEY, stream: 'st1', state: 'paused', reason: '<b>raw</b>' })
    expect(store.status(LIVE_KEY)?.reason).toBe('other')
    store.applyEvent({ session_key: LIVE_KEY, stream: 'st1', state: 'paused', reason: 42 })
    expect(store.status(LIVE_KEY)?.reason).toBe('other')
    store.applyEvent({ session_key: LIVE_KEY, stream: 'st1', state: 'live', reason: 'secure_field' })
    expect(store.status(LIVE_KEY)?.reason).toBeNull()
    store.applyEvent({ session_key: LIVE_KEY, stream: 'st1', state: 'exploded', reason: '' })
    store.applyEvent({ session_key: '', stream: 'st1', state: 'ended', reason: 'busy' })
    store.applyEvent({ session_key: LIVE_KEY, stream: 'x'.repeat(40), state: 'ended', reason: 'busy' })
    for (const data of [null, 'ended', 42]) store.applyEvent(data)
    expect(store.status(LIVE_KEY)?.state).toBe('live')
  })

  it('hands each frame to every listener of its session until that listener leaves', () => {
    const store = new ComputerUseLiveStore()
    const first = vi.fn()
    const second = vi.fn()
    const leaveFirst = store.subscribeFrames(LIVE_KEY, first)
    const leaveSecond = store.subscribeFrames(LIVE_KEY, second)
    store.applyBinary(liveFrame(1))
    leaveFirst()
    store.applyBinary(liveFrame(2))
    leaveSecond()
    store.applyBinary(liveFrame(3))
    expect(first.mock.calls.map(([frame]) => frame.header.seq)).toEqual([1])
    expect(second.mock.calls.map(([frame]) => frame.header.seq)).toEqual([1, 2])
  })

  it('forgets what a closed socket said', () => {
    const store = new ComputerUseLiveStore()
    store.applyEvent({ session_key: LIVE_KEY, stream: 'st1', state: 'live', reason: '' })
    store.reset()
    expect(store.status(LIVE_KEY)).toBeNull()
  })

  it('drops what an earlier socket said once another one opens, also without a close', () => {
    const store = new ComputerUseLiveStore()
    store.opened()
    store.applyEvent({ session_key: LIVE_KEY, stream: 'st1', state: 'live', reason: '' })
    expect(store.reopens()).toBe(0)
    store.opened()
    expect(store.status(LIVE_KEY)).toBeNull()
    expect(store.reopens()).toBe(1)
  })

  it('keeps the newest frame of each session while a panel joins, for that session only', () => {
    const store = new ComputerUseLiveStore()
    store.join()
    store.applyBinary(liveFrame(1))
    store.applyBinary(liveFrame(2))
    store.applyBinary(liveFrame(7, { session_key: 'other' }))
    const mine = vi.fn()
    const theirs = vi.fn()
    store.subscribeFrames(LIVE_KEY, mine)
    store.subscribeFrames('other', theirs)
    expect(mine.mock.calls.map(c => [c[0].header.session_key, c[0].header.seq])).toEqual([[LIVE_KEY, 2]])
    expect(theirs.mock.calls.map(c => [c[0].header.session_key, c[0].header.seq])).toEqual([['other', 7]])
  })

  it('hands a waiting frame to one listener, never again after a newer one', () => {
    const store = new ComputerUseLiveStore()
    store.join()
    store.applyBinary(liveFrame(1))
    const first = vi.fn()
    const unsubscribe = store.subscribeFrames(LIVE_KEY, first)
    store.applyBinary(liveFrame(2))
    expect(first.mock.calls.map(c => c[0].header.seq)).toEqual([1, 2])
    unsubscribe()
    const second = vi.fn()
    store.subscribeFrames(LIVE_KEY, second)
    expect(second).not.toHaveBeenCalled()
  })

  it('keeps no frame while no panel joins, and drops what waits once the last one leaves', () => {
    const store = new ComputerUseLiveStore()
    store.applyBinary(liveFrame(1))
    const early = vi.fn()
    store.subscribeFrames(LIVE_KEY, early)()
    expect(early).not.toHaveBeenCalled()
    const leaveA = store.join()
    const leaveB = store.join()
    store.applyBinary(liveFrame(2))
    leaveA()
    leaveA()
    const kept = vi.fn()
    store.subscribeFrames(LIVE_KEY, kept)()
    expect(kept.mock.calls.map(c => c[0].header.seq)).toEqual([2])
    store.applyBinary(liveFrame(3))
    leaveB()
    const late = vi.fn()
    store.subscribeFrames(LIVE_KEY, late)
    expect(late).not.toHaveBeenCalled()
  })

  it('keeps a frame for a panel that joins after one that left only once the store was reset', () => {
    const store = new ComputerUseLiveStore()
    const leaveEarlier = store.join()
    store.__resetForTests()
    leaveEarlier()
    store.join()
    store.applyBinary(liveFrame(1))
    const seen = vi.fn()
    store.subscribeFrames(LIVE_KEY, seen)
    expect(seen.mock.calls.map(c => c[0].header.seq)).toEqual([1])
  })

  it('drops a waiting frame once its stream ends, another stream is named, or the socket changes', () => {
    const cases: Array<[string, (store: ComputerUseLiveStore) => void]> = [
      ['ended', s => s.applyEvent({ session_key: LIVE_KEY, stream: 'st1', state: 'ended', reason: 'not_driving' })],
      ['another stream', s => s.applyEvent({ session_key: LIVE_KEY, stream: 'st2', state: 'paused', reason: 'blank' })],
      ['closed', s => s.reset()],
      ['another socket', s => { s.opened(); s.opened() }],
    ]
    for (const [name, change] of cases) {
      const store = new ComputerUseLiveStore()
      store.join()
      store.applyBinary(liveFrame(1))
      change(store)
      const seen = vi.fn()
      store.subscribeFrames(LIVE_KEY, seen)
      expect(seen, name).not.toHaveBeenCalled()
    }
    // A pause of the same stream keeps it: it is the picture the stream showed last.
    const store = new ComputerUseLiveStore()
    store.join()
    store.applyBinary(liveFrame(1))
    store.applyEvent({ session_key: LIVE_KEY, stream: 'st1', state: 'paused', reason: 'secure_field' })
    const seen = vi.fn()
    store.subscribeFrames(LIVE_KEY, seen)
    expect(seen).toHaveBeenCalledTimes(1)
  })
})

describe('the desktop view', () => {
  it('says it watches when it opens, beats every heartbeat_s, and stops when it collapses', async () => {
    vi.useFakeTimers({ toFake: ['setTimeout', 'clearTimeout'] })
    renderWithProviders(<ComputerUseLiveView />)
    await act(async () => { pushRelayFrame() })
    await settle()
    expect(visibility.mock.calls).toEqual([[RELAY_KEY, true]])
    await act(async () => { vi.advanceTimersByTime(10_000) })
    await settle()
    expect(visibility.mock.calls).toEqual([[RELAY_KEY, true], [RELAY_KEY, true]])
    await act(async () => { screen.getByLabelText('Minimize live desktop view to corner').click() })
    await settle()
    expect(visibility.mock.calls.at(-1)).toEqual([RELAY_KEY, false])
    await act(async () => { vi.advanceTimersByTime(30_000) })
    await settle()
    expect(visibility.mock.calls.filter(c => c[1] === true)).toHaveLength(2)
  })

  it('sends the closing post only once the open one was answered, so it lands last', async () => {
    let answer: (v: unknown) => void = () => {}
    visibility.mockImplementationOnce(() => new Promise((resolve) => { answer = resolve }))
    renderWithProviders(<ComputerUseLiveView />)
    await act(async () => { pushRelayFrame() })
    await settle()
    await act(async () => { screen.getByLabelText('Minimize live desktop view to corner').click() })
    await settle()
    expect(visibility.mock.calls).toEqual([[RELAY_KEY, true]])
    await act(async () => { answer({ ok: true, session_key: LIVE_KEY, visible: true, heartbeat_s: 10 }) })
    await settle()
    expect(visibility.mock.calls).toEqual([[RELAY_KEY, true], [RELAY_KEY, false]])
  })

  it('stops asking once the gateway says this page is not the owner', async () => {
    vi.useFakeTimers({ toFake: ['setTimeout', 'clearTimeout'] })
    visibility.mockImplementation(async () => ({ ok: false, code: 'owner_only' }))
    renderWithProviders(<ComputerUseLiveView />)
    await act(async () => { pushRelayFrame() })
    await settle()
    await act(async () => { vi.advanceTimersByTime(60_000) })
    await settle()
    expect(visibility.mock.calls.filter(c => c[1] === true)).toHaveLength(1)
  })

  it('keeps asking while the view is only turned off, so turning it on needs no reload', async () => {
    vi.useFakeTimers({ toFake: ['setTimeout', 'clearTimeout'] })
    visibility.mockImplementation(async () => ({ ok: false, code: 'live_off' }))
    renderWithProviders(<ComputerUseLiveView />)
    await act(async () => { pushRelayFrame() })
    await settle()
    await act(async () => { vi.advanceTimersByTime(10_000) })
    await settle()
    expect(visibility.mock.calls.filter(c => c[1] === true)).toHaveLength(2)
  })

  it.each(['live_off', 'computer_use_disabled'])(
    'still says it left while its beats are refused %s, so the gateway drops its watch',
    async (code) => {
      visibility.mockImplementation(async (_key: string, visible: boolean) => visible
        ? { ok: false, code }
        : { ok: true, session_key: LIVE_KEY, visible, heartbeat_s: 10 })
      const { unmount } = renderWithProviders(<ComputerUseLiveView />)
      await act(async () => { pushRelayFrame() })
      await settle()
      await act(async () => { minimize() })
      await settle()
      await act(async () => { reopen() })
      await settle()
      unmount()
      await settle()
      expect(visibility.mock.calls).toEqual([
        [RELAY_KEY, true], [RELAY_KEY, false], [RELAY_KEY, true], [RELAY_KEY, false],
      ])
    },
  )

  it('stops watching while the tab is hidden', async () => {
    renderWithProviders(<ComputerUseLiveView />)
    await act(async () => { pushRelayFrame() })
    await settle()
    const hidden = vi.spyOn(document, 'visibilityState', 'get').mockReturnValue('hidden')
    await act(async () => { document.dispatchEvent(new Event('visibilitychange')) })
    await settle()
    expect(visibility.mock.calls.at(-1)).toEqual([RELAY_KEY, false])
    hidden.mockReturnValue('visible')
    await act(async () => { document.dispatchEvent(new Event('visibilitychange')) })
    await settle()
    expect(visibility.mock.calls.at(-1)).toEqual([RELAY_KEY, true])
  })

  it('paints a live frame for the session the gateway named, then acks it', async () => {
    renderWithProviders(<ComputerUseLiveView />)
    await act(async () => { pushRelayFrame() })
    await settle()
    await act(async () => { computerUseLiveStore.applyBinary(liveFrame(3)) })
    await settle()
    expect(ctx.drawImage).toHaveBeenCalledTimes(1)
    expect(ack.mock.calls).toEqual([[LIVE_KEY, 'st1', 3]])
    const canvas = screen.getByTestId('cu-live-canvas') as HTMLCanvasElement
    expect(canvas.width).toBe(640)
    expect(canvas.className).not.toContain('hidden')
    expect(screen.queryByAltText('Live desktop view')).toBeNull()
    expect(screen.getByTestId('cu-live-status').textContent).toBe('Live · read-only')
  })

  it('paints nothing for another session and nothing before the gateway answered', async () => {
    visibility.mockImplementation(async () => ({ ok: false, code: 'live_off' }))
    renderWithProviders(<ComputerUseLiveView />)
    await act(async () => { pushRelayFrame() })
    await settle()
    await act(async () => { computerUseLiveStore.applyBinary(liveFrame(1)) })
    await act(async () => { computerUseLiveStore.applyBinary(liveFrame(2, { session_key: 'other' })) })
    await settle()
    expect(ctx.drawImage).not.toHaveBeenCalled()
    expect(ack).not.toHaveBeenCalled()
    expect(screen.getByAltText('Live desktop view')).toBeInTheDocument()
  })

  it('paints and acks a frame that came before the visibility answer, once it comes', async () => {
    const answer = holdAnswers()
    renderWithProviders(<ComputerUseLiveView />)
    await act(async () => { pushRelayFrame() })
    await settle()
    await act(async () => { computerUseLiveStore.applyBinary(liveFrame(1)) })
    await settle()
    expect(ctx.drawImage).not.toHaveBeenCalled()
    await answer()
    expect(ctx.drawImage).toHaveBeenCalledTimes(1)
    expect(ack.mock.calls).toEqual([[LIVE_KEY, 'st1', 1]])
    expect(screen.getByTestId('cu-live-status').textContent).toBe('Live · read-only')
  })

  it('paints a frame that came after the answer but before the panel listened', async () => {
    let send: () => void = () => {}
    visibility.mockImplementationOnce((_key: string, visible: boolean) => new Promise(resolve => {
      send = () => resolve({ ok: true, session_key: LIVE_KEY, visible, heartbeat_s: 10 })
    }))
    renderWithProviders(<ComputerUseLiveView />)
    await act(async () => { pushRelayFrame() })
    await settle()
    await act(async () => {
      send()
      for (let i = 0; i < 5; i += 1) await Promise.resolve()
      computerUseLiveStore.applyBinary(liveFrame(1))
    })
    await settle()
    expect(ack.mock.calls).toEqual([[LIVE_KEY, 'st1', 1]])
  })

  it.each([
    ['opens again from its chip', LIVE_KEY, async () => { await act(async () => { minimize() }); await settle() },
      async () => { await act(async () => { reopen() }) }],
    ['shows again in a tab that was hidden', LIVE_KEY, () => setTabHidden(true), () => setTabHidden(false)],
    ['joins again after another socket opened', LIVE_KEY, async () => {},
      async () => { await act(async () => { computerUseLiveStore.reset(); computerUseLiveStore.opened() }) }],
    ['follows another session', 's2', async () => {}, async () => { await act(async () => { pushRelayFrame('dashboard:s2') }) }],
  ])('paints a frame that came before the answer when it %s', async (_site, key, leave, back) => {
    visibility.mockImplementation(async (k: string, visible: boolean) => (
      { ok: true, session_key: k.replace('dashboard:', ''), visible, heartbeat_s: 10 }
    ))
    computerUseLiveStore.opened()
    renderWithProviders(<ComputerUseLiveView />)
    await act(async () => { pushRelayFrame() })
    await settle()
    await leave()
    const answer = holdAnswers()
    await back()
    await settle()
    await act(async () => { computerUseLiveStore.applyBinary(liveFrame(4, { session_key: key })) })
    await settle()
    expect(ack).not.toHaveBeenCalled()
    await answer()
    expect(ack.mock.calls).toEqual([[key, 'st1', 4]])
    expect(ctx.drawImage).toHaveBeenCalledTimes(1)
  })

  it('paints no frame of another session that came while it joined', async () => {
    const answer = holdAnswers()
    renderWithProviders(<ComputerUseLiveView />)
    await act(async () => { pushRelayFrame() })
    await settle()
    await act(async () => { computerUseLiveStore.applyBinary(liveFrame(1, { session_key: 'other' })) })
    await answer()
    expect(ctx.drawImage).not.toHaveBeenCalled()
    expect(ack).not.toHaveBeenCalled()
  })

  it('never paints a frame that waited again after a newer one', async () => {
    vi.useFakeTimers({ toFake: ['setTimeout', 'clearTimeout'] })
    const answer = holdAnswers()
    renderWithProviders(<ComputerUseLiveView />)
    await act(async () => { pushRelayFrame() })
    await settle()
    await act(async () => { computerUseLiveStore.applyBinary(liveFrame(1)) })
    await answer()
    await act(async () => { computerUseLiveStore.applyBinary(liveFrame(2)) })
    await settle()
    // One beat is refused, so the panel stops listening, and the next one is answered.
    visibility.mockImplementationOnce(async () => ({ ok: false, code: 'unknown_session' }))
    await act(async () => { vi.advanceTimersByTime(10_000) })
    await settle()
    await act(async () => { vi.advanceTimersByTime(10_000) })
    await settle()
    expect(visibility.mock.calls.filter(c => c[1] === true)).toHaveLength(3)
    expect(ack.mock.calls).toEqual([[LIVE_KEY, 'st1', 1], [LIVE_KEY, 'st1', 2]])
    expect(ctx.drawImage).toHaveBeenCalledTimes(2)
  })

  it('drops a frame that waited when the panel stops watching before the answer', async () => {
    const answer = holdAnswers()
    renderWithProviders(<ComputerUseLiveView />)
    await act(async () => { pushRelayFrame() })
    await settle()
    await act(async () => { computerUseLiveStore.applyBinary(liveFrame(1)) })
    await act(async () => { minimize() })
    await answer()
    await act(async () => { reopen() })
    await settle()
    expect(visibility.mock.calls.at(-1)).toEqual([RELAY_KEY, true])
    expect(ctx.drawImage).not.toHaveBeenCalled()
    expect(ack).not.toHaveBeenCalled()
  })

  it('keeps the last live frame and its time on the canvas when the stream pauses', async () => {
    const now = vi.spyOn(Date, 'now').mockReturnValue(Date.UTC(2026, 0, 1, 9, 0, 0))
    renderWithProviders(<ComputerUseLiveView />)
    await act(async () => { pushRelayFrame() })
    await settle()
    now.mockReturnValue(Date.UTC(2026, 0, 1, 9, 0, 30))
    await act(async () => { computerUseLiveStore.applyBinary(liveFrame(1)) })
    await settle()
    expect(dot().className).toContain('animate-pulse')
    expect(screen.queryByTestId('cu-live-time')).toBeNull()
    now.mockReturnValue(Date.UTC(2026, 0, 1, 9, 5, 0))
    await act(async () => {
      computerUseLiveStore.applyEvent({ session_key: LIVE_KEY, stream: 'st1', state: 'paused', reason: 'secure_field' })
    })
    expect((screen.getByTestId('cu-live-canvas') as HTMLCanvasElement).className).not.toContain('hidden')
    expect(screen.queryByAltText('Live desktop view')).toBeNull()
    expect(screen.getByTestId('cu-live-status').textContent).toBe('Paused: password field')
    expect(screen.getByTestId('cu-live-time').textContent).toBe(`updated ${fmtTimeNumeric(Date.UTC(2026, 0, 1, 9, 0, 30))}`)
    expect(dot().className).not.toContain('animate-pulse')
  })

  it('keeps the last live frame when the stream ends', async () => {
    renderWithProviders(<ComputerUseLiveView />)
    await act(async () => { pushRelayFrame() })
    await settle()
    await act(async () => { computerUseLiveStore.applyBinary(liveFrame(1)) })
    await settle()
    for (const reason of ['not_driving', 'not_watched']) {
      await act(async () => {
        computerUseLiveStore.applyEvent({ session_key: LIVE_KEY, stream: 'st1', state: 'ended', reason })
      })
      expect((screen.getByTestId('cu-live-canvas') as HTMLCanvasElement).className, reason).not.toContain('hidden')
      expect(screen.queryByAltText('Live desktop view'), reason).toBeNull()
      expect(dot().className, reason).not.toContain('animate-pulse')
    }
    expect(screen.getByTestId('cu-live-status').textContent).toBe('Last screenshot')
  })

  it('keeps the last live frame and a still dot while a new stream has painted nothing yet', async () => {
    renderWithProviders(<ComputerUseLiveView />)
    await act(async () => { pushRelayFrame() })
    await settle()
    await act(async () => { computerUseLiveStore.applyBinary(liveFrame(1)) })
    await settle()
    await act(async () => {
      computerUseLiveStore.applyEvent({ session_key: LIVE_KEY, stream: 'st2', state: 'live', reason: '' })
    })
    expect((screen.getByTestId('cu-live-canvas') as HTMLCanvasElement).className).not.toContain('hidden')
    expect(screen.queryByAltText('Live desktop view')).toBeNull()
    expect(screen.getByTestId('cu-live-status').textContent).toBe('Last screenshot')
    expect(dot().className).not.toContain('animate-pulse')
    // The new stream's first frame is what makes the dot pulse again.
    await act(async () => { computerUseLiveStore.applyBinary(liveFrame(2, { stream: 'st2' })) })
    await settle()
    expect(screen.getByTestId('cu-live-status').textContent).toBe('Live · read-only')
    expect(dot().className).toContain('animate-pulse')
  })

  it('keeps a still dot under the relayed picture until a new stream paints its first frame', async () => {
    renderWithProviders(<ComputerUseLiveView />)
    await act(async () => { pushRelayFrame() })
    await settle()
    expect(dot().className).toContain('animate-pulse')
    await act(async () => {
      computerUseLiveStore.applyEvent({ session_key: LIVE_KEY, stream: 'st1', state: 'live', reason: '' })
    })
    expect(canvasHidden()).toBe(true)
    expect(screen.getByAltText('Live desktop view')).toBeInTheDocument()
    expect(screen.getByTestId('cu-live-status').textContent).toBe('Last screenshot')
    expect(dot().className).not.toContain('animate-pulse')
    await act(async () => { computerUseLiveStore.applyBinary(liveFrame(1)) })
    await settle()
    expect(canvasHidden()).toBe(false)
    expect(dot().className).toContain('animate-pulse')
  })

  it('lets only a relay frame newer than the last live frame replace it', async () => {
    const now = vi.spyOn(Date, 'now').mockReturnValue(Date.UTC(2026, 0, 1, 9, 0, 0))
    renderWithProviders(<ComputerUseLiveView />)
    await act(async () => { pushRelayFrame() })
    await settle()
    now.mockReturnValue(Date.UTC(2026, 0, 1, 9, 0, 10))
    await act(async () => { computerUseLiveStore.applyBinary(liveFrame(1)) })
    await settle()
    // While the stream is live its canvas stays, also over a newer relay frame.
    now.mockReturnValue(Date.UTC(2026, 0, 1, 9, 0, 20))
    await act(async () => { pushRelayFrame() })
    expect((screen.getByTestId('cu-live-canvas') as HTMLCanvasElement).className).not.toContain('hidden')
    await act(async () => {
      computerUseLiveStore.applyEvent({ session_key: LIVE_KEY, stream: 'st1', state: 'paused', reason: 'secure_field' })
    })
    expect(screen.getByAltText('Live desktop view')).toBeInTheDocument()
    expect((screen.getByTestId('cu-live-canvas') as HTMLCanvasElement).className).toContain('hidden')
    expect(screen.getByTestId('cu-live-time').textContent).toBe(`updated ${fmtTimeNumeric(Date.UTC(2026, 0, 1, 9, 0, 20))}`)
  })

  it('keeps the last live frame and its time when the tab hides and shows again', async () => {
    const now = vi.spyOn(Date, 'now')
    renderWithProviders(<ComputerUseLiveView />)
    await paintOneLiveFrame(now)
    await act(async () => {
      computerUseLiveStore.applyEvent({ session_key: LIVE_KEY, stream: 'st1', state: 'ended', reason: 'not_driving' })
    })
    const hidden = vi.spyOn(document, 'visibilityState', 'get').mockReturnValue('hidden')
    await act(async () => { document.dispatchEvent(new Event('visibilitychange')) })
    await settle()
    hidden.mockReturnValue('visible')
    await act(async () => { document.dispatchEvent(new Event('visibilitychange')) })
    await settle()
    expect(canvasHidden()).toBe(false)
    expect(screen.queryByAltText('Live desktop view')).toBeNull()
    expect(screen.getByTestId('cu-live-time').textContent).toBe(`updated ${fmtTimeNumeric(at(30))}`)
    expect(dot().className).not.toContain('animate-pulse')
  })

  it('shows the relayed picture and its captions after it opens from its chip, until the next live frame', async () => {
    const now = vi.spyOn(Date, 'now').mockReturnValue(at(0))
    renderWithProviders(<ComputerUseLiveView />)
    const header = () => screen.getByRole('banner').querySelector('span[title]')
    await act(async () => { pushRelayFrame(RELAY_KEY, 'TextEdit') })
    await settle()
    now.mockReturnValue(at(30))
    await act(async () => { computerUseLiveStore.applyBinary(liveFrame(1, { app: 'Calculator' })) })
    await settle()
    expect(header()?.textContent).toBe('Desktop — Calculator')
    await act(async () => { minimize() })
    await settle()
    // Collapsed, the panel watches no stream, so its chip reads as it does with the live view off.
    expect(dot().className).toContain('animate-pulse')
    await act(async () => {
      computerUseLiveStore.applyEvent({ session_key: LIVE_KEY, stream: 'st1', state: 'ended', reason: 'not_watched' })
    })
    now.mockReturnValue(at(50))
    await act(async () => { reopen() })
    await settle()
    // The canvas mounted again is blank, so the panel shows the relayed screenshot and names it.
    expect(canvasHidden()).toBe(true)
    expect(screen.getByAltText('Live desktop view')).toBeInTheDocument()
    expect(header()?.textContent).toBe('Desktop — TextEdit')
    expect(screen.getByTestId('cu-live-time').textContent).toBe(`updated ${fmtTimeNumeric(at(0))}`)
    expect(screen.getByTestId('cu-live-status').textContent).toBe('Last screenshot')
    expect(dot().className).not.toContain('animate-pulse')
    expect(createImageBitmap).toHaveBeenCalledTimes(1)
    expect(ctx.drawImage).toHaveBeenCalledTimes(1)
    expect(ack.mock.calls).toEqual([[LIVE_KEY, 'st1', 1]])
    // The next live frame takes the canvas back, with its own captions and its own ack.
    now.mockReturnValue(at(60))
    await act(async () => { computerUseLiveStore.applyBinary(liveFrame(2, { stream: 'st2', app: 'Calculator' })) })
    await settle()
    expect(canvasHidden()).toBe(false)
    expect(screen.queryByAltText('Live desktop view')).toBeNull()
    expect(header()?.textContent).toBe('Desktop — Calculator')
    expect(screen.getByTestId('cu-live-status').textContent).toBe('Live · read-only')
    expect(screen.queryByTestId('cu-live-time')).toBeNull()
    expect(dot().className).toContain('animate-pulse')
    expect(ctx.drawImage).toHaveBeenCalledTimes(2)
    expect(ack.mock.calls).toEqual([[LIVE_KEY, 'st1', 1], [LIVE_KEY, 'st2', 2]])
  })

  it('drops a frame still decoding when the panel follows another session', async () => {
    const decodes: Array<() => void> = []
    vi.stubGlobal('createImageBitmap', vi.fn(() => new Promise(resolve => { decodes.push(() => resolve({ close: vi.fn() })) })))
    visibility.mockImplementation(async (key: string, visible: boolean) => (
      { ok: true, session_key: key.replace('dashboard:', ''), visible, heartbeat_s: 10 }
    ))
    const now = vi.spyOn(Date, 'now')
    renderWithProviders(<ComputerUseLiveView />)
    await paintOneLiveFrame(now)
    expect(decodes).toHaveLength(1)
    now.mockReturnValue(at(40))
    await act(async () => { pushRelayFrame('dashboard:s2') })
    await settle()
    now.mockReturnValue(at(41))
    await act(async () => { for (const decoded of decodes) decoded() })
    await settle()
    expect(ctx.drawImage).not.toHaveBeenCalled()
    expect(ack).not.toHaveBeenCalled()
    expect(canvasHidden()).toBe(true)
    expect(screen.getByAltText('Live desktop view')).toBeInTheDocument()
    expect(screen.getByTestId('cu-live-time').textContent).toBe(`updated ${fmtTimeNumeric(at(40))}`)
  })

  it('shows the last live frame only under its own session, also when the clock steps back', async () => {
    visibility.mockImplementation(async (key: string, visible: boolean) => (
      { ok: true, session_key: key.replace('dashboard:', ''), visible, heartbeat_s: 10 }
    ))
    const now = vi.spyOn(Date, 'now')
    renderWithProviders(<ComputerUseLiveView />)
    await paintOneLiveFrame(now)
    now.mockReturnValue(at(10))
    await act(async () => { pushRelayFrame('dashboard:s2') })
    await settle()
    expect(canvasHidden()).toBe(true)
    expect(screen.getByAltText('Live desktop view')).toBeInTheDocument()
  })

  it('stops the dot pulsing when the socket closes while the last live frame shows', async () => {
    const now = vi.spyOn(Date, 'now')
    renderWithProviders(<ComputerUseLiveView />)
    await paintOneLiveFrame(now)
    await act(async () => {
      computerUseLiveStore.applyEvent({ session_key: LIVE_KEY, stream: 'st1', state: 'paused', reason: 'secure_field' })
    })
    expect(dot().className).not.toContain('animate-pulse')
    await act(async () => { computerUseLiveStore.reset() })
    expect(canvasHidden()).toBe(false)
    expect(dot().className).not.toContain('animate-pulse')
    // A newer relayed screenshot takes the canvas's place, and the dot follows the relay again.
    now.mockReturnValue(at(45))
    await act(async () => { pushRelayFrame() })
    expect(canvasHidden()).toBe(true)
    expect(dot().className).toContain('animate-pulse')
  })

  it('joins again when another socket opens, so the gateway tells it the state again', async () => {
    computerUseLiveStore.opened()
    renderWithProviders(<ComputerUseLiveView />)
    await act(async () => { pushRelayFrame() })
    await settle()
    expect(visibility.mock.calls).toEqual([[RELAY_KEY, true]])
    await act(async () => {
      computerUseLiveStore.reset()
      computerUseLiveStore.opened()
    })
    await settle()
    expect(visibility.mock.calls).toEqual([[RELAY_KEY, true], [RELAY_KEY, false], [RELAY_KEY, true]])
  })

  it('reads as main does while no stream runs, and names the live stream apart', async () => {
    renderWithProviders(<ComputerUseLiveView />)
    await act(async () => { window.dispatchEvent(new Event('kirocrew-toggle-computer-use-live')) })
    expect(screen.getByTestId('cu-live-status').textContent).toBe('Read-only')
    expect(dot().className).not.toContain('animate-pulse')
    await act(async () => { pushRelayFrame() })
    await settle()
    expect(screen.getByTestId('cu-live-status').textContent).toBe('Read-only')
    expect(dot().className).toContain('animate-pulse')
    await act(async () => { screen.getByLabelText('Enlarge live desktop view').click() })
    expect(screen.getByTestId('cu-live-status').textContent).toBe('Read-only — relayed from the agent’s own screenshots')
    expect(dot().className).toContain('animate-pulse')
    await act(async () => { computerUseLiveStore.applyBinary(liveFrame(1)) })
    await settle()
    expect(screen.getByTestId('cu-live-status').textContent).toBe('Live · read-only')
  })

  it('names the app of the picture it shows: the live frame\'s on the canvas, the relay\'s otherwise', async () => {
    const now = vi.spyOn(Date, 'now').mockReturnValue(at(0))
    renderWithProviders(<ComputerUseLiveView />)
    const header = () => screen.getByRole('banner').querySelector('span[title]')
    await act(async () => { pushRelayFrame(RELAY_KEY, 'TextEdit') })
    await settle()
    expect(header()?.textContent).toBe('Desktop — TextEdit')
    // The same session reads another app without a screenshot: only the stream shows it.
    now.mockReturnValue(at(10))
    await act(async () => { computerUseLiveStore.applyBinary(liveFrame(1, { app: 'Calculator' })) })
    await settle()
    expect(canvasHidden()).toBe(false)
    expect(header()?.textContent).toBe('Desktop — Calculator')
    expect(header()?.getAttribute('title')).toBe('Desktop — Calculator')
    // Paused, a newer relayed screenshot takes the canvas's place, and its app with it.
    await act(async () => {
      computerUseLiveStore.applyEvent({ session_key: LIVE_KEY, stream: 'st1', state: 'paused', reason: 'secure_field' })
    })
    now.mockReturnValue(at(20))
    await act(async () => { pushRelayFrame(RELAY_KEY, 'TextEdit') })
    await settle()
    expect(canvasHidden()).toBe(true)
    expect(header()?.textContent).toBe('Desktop — TextEdit')
  })

  it('names no app of the relay over a live frame that names none, and still paints and acks it', async () => {
    renderWithProviders(<ComputerUseLiveView />)
    await act(async () => { pushRelayFrame(RELAY_KEY, 'TextEdit') })
    await settle()
    await act(async () => { computerUseLiveStore.applyBinary(liveFrame(1, { app: 42 })) })
    await settle()
    expect(canvasHidden()).toBe(false)
    expect(ack.mock.calls).toEqual([[LIVE_KEY, 'st1', 1]])
    expect(screen.getByRole('banner').querySelector('span[title]')?.textContent).toBe('Desktop — live')
  })

  it('renders every reason as catalog text, never the raw code', async () => {
    renderWithProviders(<ComputerUseLiveView />)
    await act(async () => { pushRelayFrame() })
    await settle()
    for (const reason of [...COMPUTER_USE_LIVE_REASONS, 'something_new']) {
      await act(async () => {
        computerUseLiveStore.applyEvent({ session_key: LIVE_KEY, stream: 'st1', state: 'ended', reason })
      })
      const text = screen.getByTestId('cu-live-status').textContent ?? ''
      expect(text, reason).not.toBe(reason)
      expect(text, reason).not.toContain('_')
      expect(text, reason).not.toMatch(/^components\./)
    }
    expect(screen.getByTestId('cu-live-status').textContent).toBe('Paused')
  })
})

describe('panelCaption', () => {
  const LIVE: ComputerUseLiveStatus = { stream: 'st1', state: 'live', reason: null }
  const PAUSED: ComputerUseLiveStatus = { stream: 'st1', state: 'paused', reason: 'secure_field' }
  const ENDED: ComputerUseLiveStatus = { stream: 'st1', state: 'ended', reason: 'not_watched' }
  const NEW_STREAM: ComputerUseLiveStatus = { stream: 'st2', state: 'live', reason: null }
  const RELAY = { frame: 'data:image/jpeg;base64,QUJD', lastTs: 20, appName: 'TextEdit' }
  const NEWER_RELAY = { ...RELAY, lastTs: 40 }
  const NO_RELAY = { frame: null, lastTs: null, appName: null }
  const RELAYED = 'Read-only — relayed from the agent’s own screenshots'
  /** A live frame painted at 30, of Calculator; `live` while its stream is. */
  const painted = (status: ComputerUseLiveStatus | null, live = false): LiveViewState =>
    ({ status, paintedAt: 30, app: 'Calculator', live })
  const unpainted = (status: ComputerUseLiveStatus | null): LiveViewState =>
    ({ status, paintedAt: null, app: null, live: false })
  const onCanvas = (line: string, pulse = false) =>
    ({ canvas: true, app: 'Calculator', at: pulse ? null : 30, line, pulse })
  const onRelay = (line: string, pulse = false, at = 20) => ({ canvas: false, app: 'TextEdit', at, line, pulse })
  const empty = (line: string) => ({ canvas: false, app: null, at: null, line, pulse: false })

  it.each([
    ['a live stream, over a newer relay', painted(LIVE, true), NEWER_RELAY, false, onCanvas('Live · read-only', true)],
    ['a live frame that names no app, over a relay that names one',
      { ...painted(LIVE, true), app: null }, RELAY, true, { ...onCanvas('Live · read-only', true), app: null }],
    ['a paused stream, its frame newer than the relay', painted(PAUSED), RELAY, false, onCanvas('Paused: password field')],
    ['a paused stream and a relay as old as its frame', painted(PAUSED), { ...RELAY, lastTs: 30 }, false,
      onCanvas('Paused: password field')],
    ['a stream the panel stopped watching', painted(ENDED), RELAY, true, onCanvas('Last screenshot')],
    ['a closed socket under the last live frame', painted(null), RELAY, true, onCanvas('Last screenshot')],
    ['a new stream that painted nothing yet, over the last live frame', painted(NEW_STREAM), RELAY, true,
      onCanvas('Last screenshot')],
    ['a paused stream and a relay newer than its frame', painted(PAUSED), NEWER_RELAY, false,
      onRelay('Paused: password field', false, 40)],
    ['a closed socket and a relay newer than the live frame', painted(null), NEWER_RELAY, false,
      onRelay('Read-only', true, 40)],
    ['no stream under a relay, compact', unpainted(null), RELAY, false, onRelay('Read-only', true)],
    ['no stream under a relay, wide', unpainted(null), RELAY, true, onRelay(RELAYED, true)],
    ['no stream and nothing yet, compact', unpainted(null), NO_RELAY, false, empty('Read-only')],
    ['no stream and nothing yet, wide', unpainted(null), NO_RELAY, true, empty(RELAYED)],
    ['a stream that painted nothing yet, under a relay', unpainted(LIVE), RELAY, true, onRelay('Last screenshot')],
    ['a stream that painted nothing yet, and no relay', unpainted(LIVE), NO_RELAY, true, empty('Read-only')],
    ['a paused stream that painted nothing, under a relay', unpainted(PAUSED), RELAY, true,
      onRelay('Paused: password field')],
    ['a stream the panel stopped watching that painted nothing, under a relay', unpainted(ENDED), RELAY, false,
      onRelay('Last screenshot')],
  ])('captions %s', (_name, live, relay, wide, expected) => {
    expect(panelCaption(live, relay, wide)).toEqual(expected)
  })
})

describe('the visibility post', () => {
  const endpoints = (post: ClientTransport['post']) =>
    createBrowserAndComputerUseEndpoints({ post, get: vi.fn(), put: vi.fn(), j: (r: Response) => r.json() } as unknown as ClientTransport).hostAutomation

  it('names this tab, so one tab closing leaves another watching', async () => {
    const post = vi.fn(async () => new Response(JSON.stringify({ ok: true, session_key: LIVE_KEY, visible: true, heartbeat_s: 10 })))
    await endpoints(post).computerUseLiveVisibility(RELAY_KEY, true)
    expect(post).toHaveBeenCalledWith('/api/computer-use/live/visibility', { session_key: RELAY_KEY, visible: true, client: TAB_ID })
  })

  it('reads a refusal as its code', async () => {
    for (const [status, code] of [[403, 'owner_only'], [403, 'live_off'], [404, 'unknown_session']] as const) {
      const post = vi.fn(async () => new Response(JSON.stringify({ error: 'no', code }), { status }))
      expect(await endpoints(post).computerUseLiveVisibility(RELAY_KEY, true)).toEqual({ ok: false, code })
    }
    const garbled = vi.fn(async () => new Response('<html>', { status: 403 }))
    expect(await endpoints(garbled).computerUseLiveVisibility(RELAY_KEY, true)).toEqual({ ok: false, code: '' })
  })
})

describe('saving the live view setting', () => {
  it('merges a live patch key by key, as the PUT does', () => {
    const prev = { enabled: true, live: { enabled: false, max_fps: 2, max_fps_choices: [1, 2, 5] } } as unknown as ComputerUseConfigData
    expect(optimisticConfig(prev, { live: { enabled: true } }).live).toEqual({ enabled: true, max_fps: 2, max_fps_choices: [1, 2, 5] })
    expect(optimisticConfig(prev, { attach_screenshot: true }).live).toBe(prev.live)
  })
})

describe('useWebSocket and the live store', () => {
  const sockets: MockWebSocket[] = []
  class MockWebSocket {
    static OPEN = 1
    static CONNECTING = 0
    readyState = MockWebSocket.CONNECTING
    onopen: ((ev: Event) => void) | null = null
    onmessage: ((ev: MessageEvent) => void) | null = null
    onclose: ((ev: CloseEvent) => void) | null = null
    onerror: ((ev: Event) => void) | null = null
    send = vi.fn()
    close = vi.fn()
    constructor() { sockets.push(this) }
    simulateOpen() { this.readyState = MockWebSocket.OPEN; this.onopen?.(new Event('open')) }
  }

  beforeEach(() => {
    sockets.length = 0
    vi.stubGlobal('WebSocket', MockWebSocket)
    // The reads a socket's open makes; nothing here is about their answers.
    vi.spyOn(api, 'chatSlots').mockResolvedValue([])
    vi.spyOn(api, 'voiceConfig').mockResolvedValue({ autoSpeak: false } as Awaited<ReturnType<typeof api.voiceConfig>>)
    vi.spyOn(api, 'approvals').mockResolvedValue([])
    vi.spyOn(api, 'notifications').mockResolvedValue({ notifications: [], unread: 0 } as Awaited<ReturnType<typeof api.notifications>>)
    vi.spyOn(api, 'chatSlotDetail').mockResolvedValue(
      { messages: [], running: false, has_more: false, total: 0, queue: [] } as unknown as Awaited<ReturnType<typeof api.chatSlotDetail>>,
    )
  })

  it('tells the store when its socket opens and when it closes', () => {
    const opened = vi.spyOn(computerUseLiveStore, 'opened')
    const reset = vi.spyOn(computerUseLiveStore, 'reset')
    const store = createTestStore()
    const client = new QueryClient({ defaultOptions: { queries: { retry: false } } })
    renderHook(() => useWebSocket(), {
      wrapper: ({ children }: { children: React.ReactNode }) =>
        createElement(Provider, { store }, createElement(QueryClientProvider, { client }, children)),
    })
    const ws = sockets[0]
    act(() => { ws.simulateOpen() })
    expect(opened).toHaveBeenCalledTimes(1)
    expect(reset).not.toHaveBeenCalled()
    act(() => { ws.onclose?.(new CloseEvent('close', { code: 1006 })) })
    expect(reset).toHaveBeenCalledTimes(1)
  })
})
