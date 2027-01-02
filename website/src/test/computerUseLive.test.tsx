import { describe, it, expect, beforeEach, afterEach, vi } from 'vitest'
import { act, renderHook, screen } from '@testing-library/react'
import { Fragment, createElement } from 'react'
import { Provider } from 'react-redux'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import '../i18n/all'

import ComputerUseLiveCard from '../pages/chat/ComputerUseLiveCard'
import { cardCaption } from '../pages/chat/computerUseLiveCaption'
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
import { readFileSync } from 'node:fs'
import { resolve } from 'node:path'
import { useWebSocket } from '../hooks/useWebSocket'
import { createTestStore, renderWithProviders } from './helpers'

/** The card's time: in one piece, so no space in it is one a line can break at. */
const clock = (ts: number) => fmtTimeNumeric(ts).replaceAll(' ', '\u00a0')

/**
 * The owner's live view of the driven window: the socket store, the chat card's
 * visibility posts and heartbeats, painting and acks, the caption's closed set of
 * reasons, the settings save that keeps the frame rate, and what `useWebSocket`
 * tells the store about each socket (a close drops what it said, an open lets a
 * later socket ask every watching card to join again).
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

/** The observer the card uses for on-screen; tests fire it by hand. */
let observed: { cb: IntersectionObserverCallback; el: Element }[] = []
class FakeIO {
  constructor(private cb: IntersectionObserverCallback) {}
  observe(el: Element) { observed.push({ cb: this.cb, el }) }
  disconnect() { observed = observed.filter(o => o.cb !== this.cb) }
  unobserve() {}
  takeRecords() { return [] }
  root = null
  rootMargin = ''
  thresholds = []
}
function intersect(visible: boolean) {
  for (const o of observed) o.cb([{ isIntersecting: visible, target: o.el } as IntersectionObserverEntry], o as unknown as IntersectionObserver)
}

let ctx: { drawImage: ReturnType<typeof vi.fn> }
let visibility: ReturnType<typeof vi.fn>
let ack: ReturnType<typeof vi.fn>
/** The client id each visibility post named, in post order. */
let clients: (string | undefined)[]

beforeEach(() => {
  localStorage.clear()
  computerUseLiveStore.__resetForTests()
  observed = []
  vi.stubGlobal('IntersectionObserver', FakeIO)
  ctx = { drawImage: vi.fn() }
  vi.spyOn(HTMLCanvasElement.prototype, 'getContext').mockReturnValue(ctx as unknown as CanvasRenderingContext2D)
  vi.stubGlobal('createImageBitmap', vi.fn(async () => ({ close: vi.fn() })))
  visibility = vi.fn(async (_key: string, visible: boolean) => ({ ok: true, session_key: LIVE_KEY, visible, heartbeat_s: 10 }))
  ack = vi.fn(async () => ({ ok: true, acked: true }))
  clients = []
  vi.spyOn(api, 'computerUseLiveVisibility').mockImplementation(((key: string, visible: boolean, client?: string) => {
    clients.push(client)
    return visibility(key, visible)
  }) as typeof api.computerUseLiveVisibility)
  // Read as (session, stream, seq); a sub-agent's run id is checked in `turnLiveCards.test.tsx`.
  vi.spyOn(api, 'computerUseLiveAck').mockImplementation(((key: string, stream: string, seq: number) => ack(key, stream, seq)) as typeof api.computerUseLiveAck)
})
afterEach(() => {
  computerUseLiveStore.__resetForTests()
  vi.unstubAllGlobals()
  vi.restoreAllMocks()
  vi.useRealTimers()
})

const settle = () => act(async () => { for (let i = 0; i < 20; i += 1) await Promise.resolve() })
const badge = () => screen.queryByTestId('cu-live-badge')
const relayed = () => screen.queryByTestId('cu-live-relayed')
const app = () => screen.getByTestId('cu-live-app').textContent
const card = (sessionKey = RELAY_KEY) => createElement(ComputerUseLiveCard, { sessionKey, anchorKey: 'call:c1', running: true })
type Shown = ReturnType<typeof renderWithProviders>
/** The running turn's card, on screen. */
async function show(ui = card()): Promise<Shown> {
  const view = renderWithProviders(ui)
  await act(async () => { intersect(true) })
  await settle()
  return view
}
const scrollOff = async () => { await act(async () => { intersect(false) }); await settle() }
const scrollBack = async () => { await act(async () => { intersect(true) }); await settle() }
const canvasHidden = () => (screen.getByTestId('cu-live-canvas') as HTMLCanvasElement).className.includes('hidden')
const at = (seconds: number) => Date.UTC(2026, 0, 1, 9, 0, seconds)

/** Relay a screenshot at 9:00:00, then paint one live frame at 9:00:30. The card must
 *  have mounted at 9:00:00 or before, so the screenshot is its turn's. */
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

  it('keeps the newest frame of each session while a card joins, for that session only', () => {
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

  it('keeps no frame while no card joins, and drops what waits once the last one leaves', () => {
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

  it('keeps a frame for a card that joins after one that left only once the store was reset', () => {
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

/** The line under the picture, which is the link itself where it says what to do. */
const lineShown = () =>
  screen.queryByTestId('cu-live-status') ?? document.querySelector('[data-testid="cu-live-settings"][href$="computer-use-status"]')

describe('the desktop card', () => {
  it('says it watches while on screen, beats every heartbeat_s, and stops once scrolled off', async () => {
    vi.useFakeTimers({ toFake: ['setTimeout', 'clearTimeout'] })
    await show()
    expect(visibility.mock.calls).toEqual([[RELAY_KEY, true]])
    await act(async () => { vi.advanceTimersByTime(10_000) })
    await settle()
    expect(visibility.mock.calls).toEqual([[RELAY_KEY, true], [RELAY_KEY, true]])
    await scrollOff()
    expect(visibility.mock.calls.at(-1)).toEqual([RELAY_KEY, false])
    await act(async () => { vi.advanceTimersByTime(30_000) })
    await settle()
    expect(visibility.mock.calls.filter(c => c[1] === true)).toHaveLength(2)
  })

  it('says nothing before it is on screen', async () => {
    renderWithProviders(card())
    await settle()
    expect(visibility).not.toHaveBeenCalled()
  })

  it('sends the closing post only once the open one was answered, so it lands last', async () => {
    let answer: (v: unknown) => void = () => {}
    visibility.mockImplementationOnce(() => new Promise((resolve) => { answer = resolve }))
    await show()
    await scrollOff()
    expect(visibility.mock.calls).toEqual([[RELAY_KEY, true]])
    await act(async () => { answer({ ok: true, session_key: LIVE_KEY, visible: true, heartbeat_s: 10 }) })
    await settle()
    expect(visibility.mock.calls).toEqual([[RELAY_KEY, true], [RELAY_KEY, false]])
  })

  it('stops asking once the gateway says this page is not the owner', async () => {
    vi.useFakeTimers({ toFake: ['setTimeout', 'clearTimeout'] })
    visibility.mockImplementation(async () => ({ ok: false, code: 'owner_only' }))
    await show()
    await act(async () => { vi.advanceTimersByTime(60_000) })
    await settle()
    expect(visibility.mock.calls.filter(c => c[1] === true)).toHaveLength(1)
  })

  it('keeps asking while the view is only turned off, so turning it on needs no reload', async () => {
    vi.useFakeTimers({ toFake: ['setTimeout', 'clearTimeout'] })
    visibility.mockImplementation(async () => ({ ok: false, code: 'live_off' }))
    await show()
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
      const { unmount } = await show()
      await scrollOff()
      await scrollBack()
      unmount()
      await settle()
      expect(visibility.mock.calls).toEqual([
        [RELAY_KEY, true], [RELAY_KEY, false], [RELAY_KEY, true], [RELAY_KEY, false],
      ])
    },
  )

  it('stops watching while the tab is hidden', async () => {
    await show()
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
    await show()
    await act(async () => { computerUseLiveStore.applyBinary(liveFrame(3)) })
    await settle()
    expect(ctx.drawImage).toHaveBeenCalledTimes(1)
    expect(ack.mock.calls).toEqual([[RELAY_KEY, 'st1', 3]])
    const canvas = screen.getByTestId('cu-live-canvas') as HTMLCanvasElement
    expect(canvas.width).toBe(640)
    expect(canvas.className).not.toContain('hidden')
    expect(relayed()).toBeNull()
    expect(screen.getByTestId('cu-live-status').textContent).toBe('Live view, read-only')
  })

  it('paints nothing for another session and nothing before the gateway answered', async () => {
    visibility.mockImplementation(async () => ({ ok: false, code: 'live_off' }))
    await show()
    await act(async () => { pushRelayFrame() })
    await settle()
    await act(async () => { computerUseLiveStore.applyBinary(liveFrame(1)) })
    await act(async () => { computerUseLiveStore.applyBinary(liveFrame(2, { session_key: 'other' })) })
    await settle()
    expect(ctx.drawImage).not.toHaveBeenCalled()
    expect(ack).not.toHaveBeenCalled()
    expect(relayed()).toBeInTheDocument()
  })

  it('paints and acks a frame that came before the visibility answer, once it comes', async () => {
    const answer = holdAnswers()
    await show()
    await act(async () => { computerUseLiveStore.applyBinary(liveFrame(1)) })
    await settle()
    expect(ctx.drawImage).not.toHaveBeenCalled()
    await answer()
    expect(ctx.drawImage).toHaveBeenCalledTimes(1)
    expect(ack.mock.calls).toEqual([[RELAY_KEY, 'st1', 1]])
    expect(screen.getByTestId('cu-live-status').textContent).toBe('Live view, read-only')
  })

  it('paints a frame that came after the answer but before the card listened', async () => {
    let send: () => void = () => {}
    visibility.mockImplementationOnce((_key: string, visible: boolean) => new Promise(resolve => {
      send = () => resolve({ ok: true, session_key: LIVE_KEY, visible, heartbeat_s: 10 })
    }))
    await show()
    await act(async () => {
      send()
      for (let i = 0; i < 5; i += 1) await Promise.resolve()
      computerUseLiveStore.applyBinary(liveFrame(1))
    })
    await settle()
    expect(ack.mock.calls).toEqual([[RELAY_KEY, 'st1', 1]])
  })

  it.each([
    ['scrolls back on screen', LIVE_KEY, () => scrollOff(), () => scrollBack()],
    ['shows again in a tab that was hidden', LIVE_KEY, () => setTabHidden(true), () => setTabHidden(false)],
    ['joins again after another socket opened', LIVE_KEY, async () => {},
      async () => { await act(async () => { computerUseLiveStore.reset(); computerUseLiveStore.opened() }) }],
    ['follows another session', 's2', async () => {}, async (view: Shown) => { view.rerender(card('dashboard:s2')) }],
  ])('paints a frame that came before the answer when it %s', async (_site, key, leave, back) => {
    visibility.mockImplementation(async (k: string, visible: boolean) => (
      { ok: true, session_key: k.replace('dashboard:', ''), visible, heartbeat_s: 10 }
    ))
    computerUseLiveStore.opened()
    const view = await show()
    await leave()
    const answer = holdAnswers()
    await back(view)
    await settle()
    await act(async () => { computerUseLiveStore.applyBinary(liveFrame(4, { session_key: key })) })
    await settle()
    expect(ack).not.toHaveBeenCalled()
    await answer()
    // Acked through the chat, which is what the gateway checks; the frame named its session.
    expect(ack.mock.calls).toEqual([[`dashboard:${key}`, 'st1', 4]])
    expect(ctx.drawImage).toHaveBeenCalledTimes(1)
  })

  it('paints no frame of another session that came while it joined', async () => {
    const answer = holdAnswers()
    await show()
    await act(async () => { computerUseLiveStore.applyBinary(liveFrame(1, { session_key: 'other' })) })
    await answer()
    expect(ctx.drawImage).not.toHaveBeenCalled()
    expect(ack).not.toHaveBeenCalled()
  })

  it('never paints a frame that waited again after a newer one', async () => {
    vi.useFakeTimers({ toFake: ['setTimeout', 'clearTimeout'] })
    const answer = holdAnswers()
    await show()
    await act(async () => { computerUseLiveStore.applyBinary(liveFrame(1)) })
    await answer()
    await act(async () => { computerUseLiveStore.applyBinary(liveFrame(2)) })
    await settle()
    // One beat is refused, so the card stops listening, and the next one is answered.
    visibility.mockImplementationOnce(async () => ({ ok: false, code: 'unknown_session' }))
    await act(async () => { vi.advanceTimersByTime(10_000) })
    await settle()
    await act(async () => { vi.advanceTimersByTime(10_000) })
    await settle()
    expect(visibility.mock.calls.filter(c => c[1] === true)).toHaveLength(3)
    expect(ack.mock.calls).toEqual([[RELAY_KEY, 'st1', 1], [RELAY_KEY, 'st1', 2]])
    expect(ctx.drawImage).toHaveBeenCalledTimes(2)
  })

  it('drops a frame that waited when the card stops watching before the answer', async () => {
    const answer = holdAnswers()
    await show()
    await act(async () => { computerUseLiveStore.applyBinary(liveFrame(1)) })
    await scrollOff()
    await answer()
    await scrollBack()
    expect(visibility.mock.calls.at(-1)).toEqual([RELAY_KEY, true])
    expect(ctx.drawImage).not.toHaveBeenCalled()
    expect(ack).not.toHaveBeenCalled()
  })

  it('keeps the last live frame and its time on the canvas when the stream pauses', async () => {
    const now = vi.spyOn(Date, 'now').mockReturnValue(at(0))
    await show()
    await act(async () => { pushRelayFrame() })
    await settle()
    now.mockReturnValue(at(30))
    await act(async () => { computerUseLiveStore.applyBinary(liveFrame(1)) })
    await settle()
    expect(badge()).not.toBeNull()
    expect(screen.queryByTestId('cu-live-time')).toBeNull()
    now.mockReturnValue(at(300))
    await act(async () => {
      computerUseLiveStore.applyEvent({ session_key: LIVE_KEY, stream: 'st1', state: 'paused', reason: 'secure_field' })
    })
    expect(canvasHidden()).toBe(false)
    expect(relayed()).toBeNull()
    expect(screen.getByTestId('cu-live-status').textContent).toBe('Live view paused: password field')
    expect(screen.getByTestId('cu-live-time').textContent).toBe(`Last live picture ${clock(at(30))}`)
    expect(badge()).toBeNull()
  })

  it('keeps the last live frame when the stream ends', async () => {
    await show()
    await act(async () => { computerUseLiveStore.applyBinary(liveFrame(1)) })
    await settle()
    for (const reason of ['not_driving', 'not_watched']) {
      await act(async () => {
        computerUseLiveStore.applyEvent({ session_key: LIVE_KEY, stream: 'st1', state: 'ended', reason })
      })
      expect(canvasHidden(), reason).toBe(false)
      expect(relayed(), reason).toBeNull()
      expect(badge(), reason).toBeNull()
    }
    // The canvas holds the stream's last frame, not a screenshot of the agent.
    expect(screen.queryByTestId('cu-live-status')).toBeNull()
  })

  it('keeps the last live frame and no badge while a new stream has painted nothing yet', async () => {
    await show()
    await act(async () => { pushRelayFrame() })
    await settle()
    await act(async () => { computerUseLiveStore.applyBinary(liveFrame(1)) })
    await settle()
    await act(async () => {
      computerUseLiveStore.applyEvent({ session_key: LIVE_KEY, stream: 'st2', state: 'live', reason: '' })
    })
    expect(canvasHidden()).toBe(false)
    expect(relayed()).toBeNull()
    expect(screen.queryByTestId('cu-live-status')).toBeNull()
    expect(badge()).toBeNull()
    // The new stream's first frame is what shows the badge again.
    await act(async () => { computerUseLiveStore.applyBinary(liveFrame(2, { stream: 'st2' })) })
    await settle()
    expect(screen.getByTestId('cu-live-status').textContent).toBe('Live view, read-only')
    expect(badge()).not.toBeNull()
  })

  it('shows no badge over the relayed picture, also while a new stream paints nothing yet', async () => {
    await show()
    await act(async () => { pushRelayFrame() })
    await settle()
    expect(badge()).toBeNull()
    await act(async () => {
      computerUseLiveStore.applyEvent({ session_key: LIVE_KEY, stream: 'st1', state: 'live', reason: '' })
    })
    expect(canvasHidden()).toBe(true)
    expect(relayed()).toBeInTheDocument()
    expect(screen.queryByTestId('cu-live-status')).toBeNull()
    expect(badge()).toBeNull()
    await act(async () => { computerUseLiveStore.applyBinary(liveFrame(1)) })
    await settle()
    expect(canvasHidden()).toBe(false)
    expect(badge()).not.toBeNull()
  })

  it('lets only a relay frame newer than the last live frame replace it', async () => {
    const now = vi.spyOn(Date, 'now').mockReturnValue(at(0))
    await show()
    await act(async () => { pushRelayFrame() })
    await settle()
    now.mockReturnValue(at(10))
    await act(async () => { computerUseLiveStore.applyBinary(liveFrame(1)) })
    await settle()
    // While the stream is live its canvas stays, also over a newer relay frame.
    now.mockReturnValue(at(20))
    await act(async () => { pushRelayFrame() })
    expect(canvasHidden()).toBe(false)
    await act(async () => {
      computerUseLiveStore.applyEvent({ session_key: LIVE_KEY, stream: 'st1', state: 'paused', reason: 'secure_field' })
    })
    expect(relayed()).toBeInTheDocument()
    expect(canvasHidden()).toBe(true)
    expect(screen.getByTestId('cu-live-time').textContent).toBe(`Agent's screenshot ${clock(at(20))}`)
  })

  it('keeps the last live frame and its time when it scrolls off, and when the tab hides and shows again', async () => {
    const now = vi.spyOn(Date, 'now').mockReturnValue(at(0))
    await show()
    await paintOneLiveFrame(now)
    await act(async () => {
      computerUseLiveStore.applyEvent({ session_key: LIVE_KEY, stream: 'st1', state: 'ended', reason: 'not_driving' })
    })
    await scrollOff()
    expect(canvasHidden()).toBe(false)
    await scrollBack()
    await setTabHidden(true)
    await setTabHidden(false)
    expect(canvasHidden()).toBe(false)
    expect(relayed()).toBeNull()
    expect(screen.getByTestId('cu-live-time').textContent).toBe(`Last live picture ${clock(at(30))}`)
    expect(badge()).toBeNull()
  })

  it('shows the relayed picture and its captions once mounted again, until the next live frame', async () => {
    const now = vi.spyOn(Date, 'now').mockReturnValue(at(0))
    const first = await show()
    await act(async () => { pushRelayFrame(RELAY_KEY, 'TextEdit') })
    await settle()
    now.mockReturnValue(at(30))
    await act(async () => { computerUseLiveStore.applyBinary(liveFrame(1, { app: 'Calculator' })) })
    await settle()
    expect(app()).toBe('Calculator')
    first.unmount()
    await settle()
    await act(async () => {
      computerUseLiveStore.applyEvent({ session_key: LIVE_KEY, stream: 'st1', state: 'ended', reason: 'not_watched' })
    })
    now.mockReturnValue(at(50))
    await show()
    // The canvas mounted again is blank, so the card shows its turn's relayed screenshot and names it.
    expect(canvasHidden()).toBe(true)
    expect(relayed()).toBeInTheDocument()
    expect(app()).toBe('TextEdit')
    expect(screen.getByTestId('cu-live-time').textContent).toBe(`Agent's screenshot ${clock(at(0))}`)
    expect(screen.queryByTestId('cu-live-status')).toBeNull()
    expect(badge()).toBeNull()
    expect(createImageBitmap).toHaveBeenCalledTimes(1)
    expect(ctx.drawImage).toHaveBeenCalledTimes(1)
    expect(ack.mock.calls).toEqual([[RELAY_KEY, 'st1', 1]])
    // The next live frame takes the canvas back, with its own captions and its own ack.
    now.mockReturnValue(at(60))
    await act(async () => { computerUseLiveStore.applyBinary(liveFrame(2, { stream: 'st2', app: 'Calculator' })) })
    await settle()
    expect(canvasHidden()).toBe(false)
    expect(relayed()).toBeNull()
    expect(app()).toBe('Calculator')
    expect(screen.getByTestId('cu-live-status').textContent).toBe('Live view, read-only')
    expect(screen.queryByTestId('cu-live-time')).toBeNull()
    expect(badge()).not.toBeNull()
    expect(ctx.drawImage).toHaveBeenCalledTimes(2)
    expect(ack.mock.calls).toEqual([[RELAY_KEY, 'st1', 1], [RELAY_KEY, 'st2', 2]])
  })

  it('drops a frame still decoding when the card follows another session', async () => {
    const decodes: Array<() => void> = []
    vi.stubGlobal('createImageBitmap', vi.fn(() => new Promise(resolve => { decodes.push(() => resolve({ close: vi.fn() })) })))
    visibility.mockImplementation(async (key: string, visible: boolean) => (
      { ok: true, session_key: key.replace('dashboard:', ''), visible, heartbeat_s: 10 }
    ))
    const now = vi.spyOn(Date, 'now').mockReturnValue(at(0))
    const view = await show()
    await paintOneLiveFrame(now)
    expect(decodes).toHaveLength(1)
    now.mockReturnValue(at(40))
    view.rerender(card('dashboard:s2'))
    await act(async () => { pushRelayFrame('dashboard:s2') })
    await settle()
    now.mockReturnValue(at(41))
    await act(async () => { for (const decoded of decodes) decoded() })
    await settle()
    expect(ctx.drawImage).not.toHaveBeenCalled()
    expect(ack).not.toHaveBeenCalled()
    expect(canvasHidden()).toBe(true)
    expect(relayed()).toBeInTheDocument()
    expect(screen.getByTestId('cu-live-time').textContent).toBe(`Agent's screenshot ${clock(at(40))}`)
  })

  it('shows the last live frame only under its own session, also when the clock steps back', async () => {
    visibility.mockImplementation(async (key: string, visible: boolean) => (
      { ok: true, session_key: key.replace('dashboard:', ''), visible, heartbeat_s: 10 }
    ))
    const now = vi.spyOn(Date, 'now').mockReturnValue(at(0))
    const view = await show()
    await paintOneLiveFrame(now)
    now.mockReturnValue(at(10))
    view.rerender(card('dashboard:s2'))
    await act(async () => { pushRelayFrame('dashboard:s2') })
    await settle()
    expect(canvasHidden()).toBe(true)
    expect(relayed()).toBeInTheDocument()
  })

  it('lets a newer relayed screenshot replace the last live frame once the socket closes', async () => {
    const now = vi.spyOn(Date, 'now').mockReturnValue(at(0))
    await show()
    await paintOneLiveFrame(now)
    await act(async () => {
      computerUseLiveStore.applyEvent({ session_key: LIVE_KEY, stream: 'st1', state: 'paused', reason: 'secure_field' })
    })
    expect(badge()).toBeNull()
    await act(async () => { computerUseLiveStore.reset() })
    expect(canvasHidden()).toBe(false)
    expect(badge()).toBeNull()
    now.mockReturnValue(at(45))
    await act(async () => { pushRelayFrame() })
    expect(canvasHidden()).toBe(true)
    expect(badge()).toBeNull()
  })

  it('joins again when another socket opens, so the gateway tells it the state again', async () => {
    computerUseLiveStore.opened()
    await show()
    expect(visibility.mock.calls).toEqual([[RELAY_KEY, true]])
    await act(async () => {
      computerUseLiveStore.reset()
      computerUseLiveStore.opened()
    })
    await settle()
    expect(visibility.mock.calls).toEqual([[RELAY_KEY, true], [RELAY_KEY, false], [RELAY_KEY, true]])
  })

  it('reads as the relay while no stream runs, says when the view is off, and names the live stream apart', async () => {
    visibility.mockImplementation(async () => ({ ok: false, code: 'live_off' }))
    const view = await show()
    expect(screen.getByTestId('cu-live-status').textContent).toBe('Live view is off')
    await act(async () => { pushRelayFrame() })
    await settle()
    expect(screen.getByTestId('cu-live-status').textContent).toBe('Live view is off')
    view.unmount()
    visibility.mockImplementation(async (_key: string, visible: boolean) => ({ ok: true, session_key: LIVE_KEY, visible, heartbeat_s: 10 }))
    await show()
    expect(screen.getByTestId('cu-live-status').textContent).toBe('Live view is on, waiting to start. This picture is from earlier.')
    await act(async () => { computerUseLiveStore.applyBinary(liveFrame(1)) })
    await settle()
    expect(screen.getByTestId('cu-live-status').textContent).toBe('Live view, read-only')
  })

  it('names the app of the picture it shows: the live frame\'s on the canvas, the relay\'s otherwise', async () => {
    const now = vi.spyOn(Date, 'now').mockReturnValue(at(0))
    await show()
    await act(async () => { pushRelayFrame(RELAY_KEY, 'TextEdit') })
    await settle()
    expect(app()).toBe('TextEdit')
    // The same session reads another app without a screenshot: only the stream shows it.
    now.mockReturnValue(at(10))
    await act(async () => { computerUseLiveStore.applyBinary(liveFrame(1, { app: 'Calculator' })) })
    await settle()
    expect(canvasHidden()).toBe(false)
    expect(app()).toBe('Calculator')
    expect(screen.getByTestId('cu-live-app').getAttribute('title')).toBe('Calculator')
    // Paused, a newer relayed screenshot takes the canvas's place, and its app with it.
    await act(async () => {
      computerUseLiveStore.applyEvent({ session_key: LIVE_KEY, stream: 'st1', state: 'paused', reason: 'secure_field' })
    })
    now.mockReturnValue(at(20))
    await act(async () => { pushRelayFrame(RELAY_KEY, 'TextEdit') })
    await settle()
    expect(canvasHidden()).toBe(true)
    expect(app()).toBe('TextEdit')
  })

  it('names no app of the relay over a live frame that names none, and still paints and acks it', async () => {
    await show()
    await act(async () => { pushRelayFrame(RELAY_KEY, 'TextEdit') })
    await settle()
    await act(async () => { computerUseLiveStore.applyBinary(liveFrame(1, { app: 42 })) })
    await settle()
    expect(canvasHidden()).toBe(false)
    expect(ack.mock.calls).toEqual([[RELAY_KEY, 'st1', 1]])
    // No app named: the window alone, never a word for the whole desktop.
    expect(app()).toBe("Agent's window")
  })

  it('renders every reason as catalog text, never the raw code', async () => {
    await show()
    await act(async () => { pushRelayFrame() })
    await settle()
    for (const reason of [...COMPUTER_USE_LIVE_REASONS, 'something_new']) {
      await act(async () => {
        computerUseLiveStore.applyEvent({ session_key: LIVE_KEY, stream: 'st1', state: 'ended', reason })
      })
      // The card ended that stream itself, so the picture alone speaks.
      if (reason === 'not_watched') { expect(screen.queryByTestId('cu-live-status')).toBeNull(); continue }
      const text = lineShown()?.textContent ?? ''
      expect(text, reason).not.toBe('')
      expect(text, reason).not.toBe(reason)
      expect(text, reason).not.toContain('_')
      expect(text, reason).not.toMatch(/^components\./)
    }
    expect(screen.getByTestId('cu-live-status').textContent).toBe('Live view paused')
  })
})

describe('two cards watching one session in one tab', () => {
  it('watch under a client id each, so one that stops leaves the other watching', async () => {
    renderWithProviders(createElement(Fragment, null, card(), card()))
    await act(async () => { intersect(true) })
    await settle()
    const watching = clients.filter((_c, i) => visibility.mock.calls[i][1] === true)
    expect(watching).toHaveLength(2)
    expect(new Set(watching).size).toBe(2)
    for (const client of watching) expect(client?.startsWith(`${TAB_ID}:`)).toBe(true)
    // The first card scrolls away: it ends its own watch, never the other's.
    const [first] = observed
    await act(async () => {
      first.cb([{ isIntersecting: false, target: first.el } as IntersectionObserverEntry], first as unknown as IntersectionObserver)
    })
    await settle()
    const left = clients.filter((_c, i) => visibility.mock.calls[i][1] === false)
    expect(left).toHaveLength(1)
    expect(watching).toContain(left[0])
    const stillWatching = watching.find(c => c !== left[0])
    expect(stillWatching).toBeDefined()
    expect(left).not.toContain(stillWatching)
  })
})

describe('cardCaption', () => {
  const LIVE: ComputerUseLiveStatus = { stream: 'st1', state: 'live', reason: null }
  const PAUSED: ComputerUseLiveStatus = { stream: 'st1', state: 'paused', reason: 'secure_field' }
  const ENDED: ComputerUseLiveStatus = { stream: 'st1', state: 'ended', reason: 'not_watched' }
  const NEW_STREAM: ComputerUseLiveStatus = { stream: 'st2', state: 'live', reason: null }
  const RELAY = { frame: 'data:image/jpeg;base64,QUJD', lastTs: 20, gatewayTs: null, appName: 'TextEdit' }
  const NEWER_RELAY = { ...RELAY, lastTs: 40 }
  const NO_RELAY = { frame: null, lastTs: null, gatewayTs: null, appName: null }
  /** No picture and nothing to say. */
  const NOTHING = 'Read-only'
  /** A view the gateway turned away as off: no stream ever ran. */
  const OFF = 'Live view is off'
  /** A stream that ran, then ended because the live view went off. */
  const STOPPED_OFF = 'Live view stopped: turned off in Settings'
  const PASSWORD = 'Live view paused: password field'
  const ENDED_OFF: ComputerUseLiveStatus = { stream: 'st1', state: 'ended', reason: 'live_off' }
  /** A live frame painted at 30, of Calculator; `live` while its stream is. */
  const painted = (status: ComputerUseLiveStatus | null, live = false): LiveViewState =>
    ({ status, paintedAt: 30, app: 'Calculator', size: { w: 640, h: 400 }, live, refusal: null, turnedOn: false })
  const unpainted = (status: ComputerUseLiveStatus | null, refusal: string | null = null): LiveViewState =>
    ({ status, paintedAt: null, app: null, size: null, live: false, refusal, turnedOn: false })
  // The three pictures: a live frame that no longer updates, a relayed screenshot, none.
  const onCanvas = (line: string | null, link: object | null = null) =>
    ({ canvas: true, app: 'Calculator', taken: `Last live picture ${clock(30)}`, line, link })
  const onRelay = (line: string | null, at = 20, link: object | null = null) =>
    ({ canvas: false, app: 'TextEdit', taken: `Agent's screenshot ${clock(at)}`, line, link })
  const empty = (line: string, link: object | null = null) => ({ canvas: false, app: null, taken: null, line, link })
  // The switch behind a line that says one is off, for the link beside it.
  const LIVE_SWITCH = 'computer-use.live-view-of-the-agent-s-window'
  const COMPUTER_USE_SWITCH = 'computer-use.enable-computer-use'
  // The desktop agent's setup, which only its Mac app shows and Settings search skips.
  const SCREENSHOTS_SWITCH = 'key:desktop-agent-screenshots'
  const DISABLED = 'Live view stopped: Computer Use off'
  const LIVE_NOW = { canvas: true, app: 'Calculator', taken: null, line: 'Live view, read-only', link: null }
  const ON = 'Live view is on, waiting to start.'
  const ON_EARLIER = `${ON} This picture is from earlier.`

  it.each([
    ['a live stream, over a newer relay', painted(LIVE, true), NEWER_RELAY, LIVE_NOW],
    ['a live frame that names no app, over a relay that names one',
      { ...painted(LIVE, true), app: null }, RELAY, { ...LIVE_NOW, app: null }],
    ['a paused stream, its frame newer than the relay', painted(PAUSED), RELAY, onCanvas(PASSWORD)],
    ['a paused stream and a relay as old as its frame', painted(PAUSED), { ...RELAY, lastTs: 30 }, onCanvas(PASSWORD)],
    ['a stream the card stopped watching', painted(ENDED), RELAY, onCanvas(null)],
    ['a closed socket under the last live frame', painted(null), RELAY, onCanvas(null)],
    ['a new stream that painted nothing yet, over the last live frame', painted(NEW_STREAM), RELAY, onCanvas(null)],
    ['a live frame kept once the gateway turned the watch away as off', { ...painted(null), refusal: 'live_off' },
      RELAY, onCanvas(STOPPED_OFF, LIVE_SWITCH)],
    ['a live frame kept once the gateway turned the watch away as Computer Use is off',
      { ...painted(null), refusal: 'computer_use_disabled' }, RELAY, onCanvas(DISABLED, COMPUTER_USE_SWITCH)],
    ['a live frame kept under another refusal', { ...painted(null), refusal: 'owner_only' }, RELAY, onCanvas(null)],
    ['a view that is on again, over its last live frame', { ...painted(null), turnedOn: true }, RELAY, onCanvas(ON_EARLIER)],
    ['a view that is on again, under a relay', { ...unpainted(null), turnedOn: true }, RELAY, onRelay(ON_EARLIER)],
    ['a view that is on again, and nothing yet', { ...unpainted(null), turnedOn: true }, NO_RELAY, empty(ON)],
    ['a view that is on again, then paused', { ...painted(PAUSED), turnedOn: true }, RELAY, onCanvas(PASSWORD)],
    ['a view that is on again, then refused as off', { ...painted(null, false), refusal: 'live_off', turnedOn: true },
      RELAY, onCanvas(STOPPED_OFF, LIVE_SWITCH)],
    ['a paused stream and a relay newer than its frame', painted(PAUSED), NEWER_RELAY, onRelay(PASSWORD, 40)],
    ['a closed socket and a relay newer than the live frame', painted(null), NEWER_RELAY, onRelay(null, 40)],
    ['no stream under a relay', unpainted(null), RELAY, onRelay(null)],
    ['a stream waiting for another window, its frame kept',
      painted({ stream: 'st1', state: 'paused', reason: 'another_window' }), RELAY,
      onCanvas('Live view paused: another window is busy. Resumes by itself.')],
    ['no stream and nothing yet', unpainted(null), NO_RELAY, empty(NOTHING)],
    ['Computer Use off, and nothing yet', unpainted(null, 'computer_use_disabled'), NO_RELAY,
      empty(DISABLED, COMPUTER_USE_SWITCH)],
    ['another refusal, and nothing yet', unpainted(null, 'owner_only'), NO_RELAY, empty(NOTHING)],
    ['the view off, under a relay', unpainted(null, 'live_off'), RELAY, onRelay(OFF, 20, LIVE_SWITCH)],
    ['the view off, and nothing yet', unpainted(null, 'live_off'), NO_RELAY, empty(OFF, LIVE_SWITCH)],
    ['Computer Use off, under a relay', unpainted(null, 'computer_use_disabled'), RELAY,
      onRelay(DISABLED, 20, COMPUTER_USE_SWITCH)],
    ['another refusal, under a relay', unpainted(null, 'owner_only'), RELAY, onRelay(null)],
    ['a stream that painted nothing yet, under a relay', unpainted(LIVE), RELAY, onRelay(null)],
    ['a stream that painted nothing yet, and no relay', unpainted(LIVE), NO_RELAY, empty(NOTHING)],
    ['a paused stream that painted nothing, under a relay', unpainted(PAUSED), RELAY, onRelay(PASSWORD)],
    ['a paused stream that painted nothing, and no relay', unpainted(PAUSED), NO_RELAY, empty(PASSWORD)],
    ['a stream the card stopped watching that painted nothing, under a relay', unpainted(ENDED), RELAY,
      onRelay(null)],
    ['a stream that ran and stopped as the view went off, its frame kept', painted(ENDED_OFF), RELAY,
      onCanvas(STOPPED_OFF, LIVE_SWITCH)],
    ['a stream that stopped as the view went off before it painted, under a relay', unpainted(ENDED_OFF), RELAY,
      onRelay(STOPPED_OFF, 20, LIVE_SWITCH)],
  ])('captions %s', (_name, live, relay, expected) => {
    expect(cardCaption(live, relay)).toEqual(expected)
  })

  // A reason speaks of the live view, never of the work, and its verb says what comes next:
  // it pauses, waits or starts later and comes back by itself, or it stopped and needs the
  // person.
  const WORDS: Record<Exclude<(typeof COMPUTER_USE_LIVE_REASONS)[number], 'not_watched'> | 'other', string> = {
    secure_field: PASSWORD,
    walk_incomplete: 'Live view paused: window too large',
    window_unavailable: 'Live view paused: window unavailable',
    minimized: 'Live view paused: window minimized',
    blank: 'Live view paused: window looks blank',
    denied_app: 'Live view paused: app not allowed',
    observation_withheld: 'Live view stopped: screenshots denied',
    no_screen_recording: 'Allow Screen Recording in Settings',
    check_pending: 'Run check in Settings',
    no_desktop_session: "Live view stopped: can't reach a desktop. Run Kiro Crew in a signed-in desktop, or start a private desktop on Linux.",
    screen_locked: 'Live view paused: screen locked',
    lock_unreadable: "Live view paused: can't check the screen lock",
    not_responding: 'Live view paused: window not responding',
    not_driving: 'Live view paused: window not in use',
    stalled: 'Live view paused: capture too slow',
    consent_pending: "Live view waits for the agent's first screenshot",
    busy: 'Live view starts when another one ends.',
    another_window: 'Live view paused: another window is busy. Resumes by itself.',
    disabled: DISABLED,
    not_allowed: 'Live view stopped: Computer Use not allowed here',
    live_off: STOPPED_OFF,
    unsupported: 'Live view not available here',
    other: 'Live view paused',
  }
  it('says each reason in the same words over every picture', () => {
    expect(Object.keys(WORDS).sort()).toEqual([...COMPUTER_USE_LIVE_REASONS, 'other'].filter(r => r !== 'not_watched').sort())
    for (const [reason, words] of Object.entries(WORDS)) {
      const status = { stream: 'st1', state: 'paused', reason } as ComputerUseLiveStatus
      const link = {
        live_off: LIVE_SWITCH, disabled: COMPUTER_USE_SWITCH, observation_withheld: SCREENSHOTS_SWITCH,
        no_screen_recording: 'key:computer-use-status', check_pending: 'key:computer-use-status',
      }[reason] ?? null
      // Beside a link to what pictures wait for, the one there says that it is an old one.
      const old = (at: number) => link === 'key:computer-use-status' ? { taken: `Last picture ${clock(at)}` } : {}
      expect(cardCaption(painted(status), RELAY)).toEqual({ ...onCanvas(words, link), ...old(30) })
      expect(cardCaption(unpainted(status), RELAY)).toEqual({ ...onRelay(words, 20, link), ...old(20) })
      expect(cardCaption(unpainted(status), NO_RELAY)).toEqual(empty(words, link))
    }
  })
})

describe('the line across the next heartbeat and a fresh mount', () => {
  const SRC = resolve(__dirname, '../../../src/kiro_crew')
  // One line end on every checkout: the slices below look for `\n`.
  const source = (path: string) => readFileSync(resolve(SRC, path), 'utf8').replaceAll('\r\n', '\n')
  const between = (text: string, from: string, to: string) => {
    const start = text.indexOf(from)
    expect(start, from).toBeGreaterThan(-1)
    const end = text.indexOf(to, start + from.length)
    expect(end, `the end of ${from}`).toBeGreaterThan(-1)
    return text.slice(start, end)
  }
  const found = (text: string, re: RegExp) => [...text.matchAll(re)].map(m => m[1])

  /** Every code the two routes can refuse with, read from the handlers. */
  const refusalCodes = () => new Set([
    ...found(source('dashboard/handlers/computer_use_live.py'), /_error\(\s*"(\w+)"/g),
    ...found(between(source('dashboard/handlers/browser_live.py'), 'async def _owner_gate', '\n\n\n'), /_error\(\s*"(\w+)"/g),
    ...found(between(source('dashboard/handlers/_shared_access.py'), 'def _owner_denial_response', ') ->'), /error_code: str = "(\w+)"/g),
    ...found(source('dashboard/handlers/source_providers.py'), /^STALE_OWNER_SESSION_CODE.*"(\w+)"/gm),
    ...found(between(source('dashboard/handlers/_shared_request_body.py'), 'async def read_bounded_json', '\nasync def open_multipart'), /"code": "(\w+)"/g),
    ...found(between(source('dashboard/handlers/_shared_request_body.py'), 'def _json_content_type_error', '\n\n\n'), /"code": "(\w+)"/g),
  ])
  /** What a card says once the switch is on again, until the stream starts: with no picture, and over one. */
  const ON = 'Live view is on, waiting to start.'
  const ON_EARLIER = `${ON} This picture is from earlier.`
  const SETTINGS = '/settings/computer-use?highlight='
  const LIVE = `${SETTINGS}computer-use.live-view-of-the-agent-s-window`
  const CU = `${SETTINGS}computer-use.enable-computer-use`
  type Seen = [line: string | null, link: string | null]
  const seen = (): Seen => [
    lineShown()?.textContent ?? null,
    screen.queryByTestId('cu-live-settings')?.getAttribute('href') ?? null,
  ]
  const beat = async () => {
    await act(async () => { await vi.advanceTimersByTimeAsync(10_000) })
    await settle()
  }
  const allow = () => visibility.mockImplementation(async (_key: string, visible: boolean) => ({ ok: true, session_key: LIVE_KEY, visible, heartbeat_s: 10 }))
  const refuse = (code: string) => visibility.mockImplementation(async (_key: string, visible: boolean) => visible
    ? { ok: false, code }
    : { ok: true, session_key: LIVE_KEY, visible, heartbeat_s: 10 })

  /** What each refusal of a beat makes the card say over the last live frame, and what a
   *  card that mounts later says over a relayed screenshot. The other codes say nothing
   *  about the live view, so the picture speaks alone. */
  const NOT_ALLOWED = 'Live view stopped: Computer Use not allowed here'
  const SAYS: Record<string, { kept: Seen; fresh: Seen }> = {
    live_off: { kept: ['Live view stopped: turned off in Settings', LIVE], fresh: ['Live view is off', LIVE] },
    computer_use_disabled: { kept: ['Live view stopped: Computer Use off', CU], fresh: ['Live view stopped: Computer Use off', CU] },
    // A policy, or this edition, is over the switch: no link to one nobody here can move.
    computer_use_not_allowed: { kept: [NOT_ALLOWED, null], fresh: [NOT_ALLOWED, null] },
  }
  const SILENT = [
    'owner_only', 'stale_session_reauth', 'internal_secret_required', 'unknown_session', 'invalid_json', 'invalid_visible', 'invalid_client', 'invalid_run', 'unknown_run',
    'invalid_seq', 'invalid_stream', 'payload_too_large', 'body_not_object', 'unsupported_media_type',
  ]

  it('has a row for every code the routes can answer', () => {
    const rows = new Set([...Object.keys(SAYS), ...SILENT])
    const codes = refusalCodes()
    expect(codes.size).toBeGreaterThan(8)
    expect([...codes].filter(code => !rows.has(code))).toEqual([])
    // No row outlives its code.
    expect([...rows].filter(code => !codes.has(code))).toEqual([])
  })

  it.each([...Object.keys(SAYS), ...SILENT])('a beat refused %s', async code => {
    vi.useFakeTimers({ toFake: ['setTimeout', 'clearTimeout'] })
    const says = SAYS[code] ?? { kept: [null, null], fresh: [null, null] }
    const { unmount } = await show()
    await act(async () => { computerUseLiveStore.applyBinary(liveFrame(1)) })
    await settle()
    expect(seen()).toEqual(['Live view, read-only', null])
    refuse(code)
    await beat()
    expect(seen(), 'kept').toEqual(says.kept)
    await beat()
    expect(seen(), 'a beat later').toEqual(says.kept)
    unmount()
    await act(async () => { pushRelayFrame() })
    await show()
    await act(async () => { pushRelayFrame() })
    await settle()
    expect(seen(), 'fresh').toEqual(says.fresh)
  })

  // The two switches: the stream names the reason first, then every beat is refused.
  it.each([['live_off', 'live_off'], ['disabled', 'computer_use_disabled'], ['not_allowed', 'computer_use_not_allowed']])(
    'a stream that ended %s says the same once its beats are refused %s', async (reason, code) => {
      vi.useFakeTimers({ toFake: ['setTimeout', 'clearTimeout'] })
      await show()
      await act(async () => { computerUseLiveStore.applyBinary(liveFrame(1)) })
      await settle()
      await act(async () => { computerUseLiveStore.applyEvent({ session_key: LIVE_KEY, stream: 'st1', state: 'ended', reason }) })
      expect(seen()).toEqual(SAYS[code].kept)
      refuse(code)
      await beat()
      expect(seen()).toEqual(SAYS[code].kept)
      // Turned on again: the next beat is answered, and nothing says a switch is off.
      allow()
      await beat()
      expect(seen()).toEqual([ON_EARLIER, null])
    })

  // The agent is idle from here on, so the gateway sends no event: the answered post is
  // all the page hears of a switch that is back on.
  const ENDED_OFF = [['live_off', 'live_off'], ['disabled', 'computer_use_disabled'], ['not_allowed', 'computer_use_not_allowed']] as const
  const endAs = (reason: string) => act(async () => {
    computerUseLiveStore.applyEvent({ session_key: LIVE_KEY, stream: 'st1', state: 'ended', reason })
  })
  it.each(ENDED_OFF)('a stream that ended %s: back from Settings with the switch on, the card asks for nothing', async (reason, code) => {
    vi.useFakeTimers({ toFake: ['setTimeout', 'clearTimeout'] })
    const { unmount } = await show()
    await act(async () => { computerUseLiveStore.applyBinary(liveFrame(1)) })
    await settle()
    await endAs(reason)
    expect(seen()).toEqual(SAYS[code].kept)
    // The link leads to Settings, so the chat unmounts; there the switch goes on.
    unmount()
    await settle()
    await show()
    await act(async () => { pushRelayFrame() })
    await settle()
    expect(seen()).toEqual([ON_EARLIER, null])
    expect(badge()).toBeNull()
    expect(screen.getByTestId('cu-live-time')).toHaveTextContent(/^Agent's screenshot /)
    await beat()
    expect(seen()).toEqual([ON_EARLIER, null])
  })

  it.each(ENDED_OFF)('a card that only met the refusal for %s says the view is on once back from Settings, until the stream starts', async (_reason, code) => {
    refuse(code)
    const { unmount } = await show()
    expect(seen()).toEqual(SAYS[code].fresh)
    unmount()
    await settle()
    allow()
    await show()
    expect(seen()).toEqual([ON, null])
    await act(async () => { computerUseLiveStore.applyBinary(liveFrame(1)) })
    await settle()
    expect(seen()).toEqual(['Live view, read-only', null])
    // A socket that closes later brings back no old news.
    await act(async () => { computerUseLiveStore.reset() })
    expect(seen()).toEqual([null, null])
  })

  it('keeps separate switch-on markers for a chat and its watched sub-agent', async () => {
    const cards = () => createElement(Fragment, null, card(), createElement(ComputerUseLiveCard, {
      sessionKey: RELAY_KEY, anchorKey: 'call:child', running: true,
      run: { id: 'child-run', session: 'child-session', name: 'Child' },
    }))
    refuse('live_off')
    const { unmount } = await show(cards())
    expect(screen.getAllByTestId('cu-live-status').map(el => el.textContent)).toEqual(['Live view is off', 'Live view is off'])
    expect(api.computerUseLiveVisibility).toHaveBeenCalledWith(RELAY_KEY, true, expect.any(String), 'child-run')
    unmount()
    await settle()
    vi.spyOn(api, 'computerUseLiveVisibility').mockImplementation(async (_key, visible, _client, run) => ({
      ok: true, session_key: run ? 'child-session' : LIVE_KEY, visible, heartbeat_s: 10,
    }))
    await show(cards())
    expect(screen.getAllByTestId('cu-live-status').map(el => el.textContent)).toEqual([ON, ON])
  })

  it.each(ENDED_OFF)('a stream that ended %s: a card that stayed drops the line at its next beat, over its last live picture', async reason => {
    vi.useFakeTimers({ toFake: ['setTimeout', 'clearTimeout'] })
    await show()
    await act(async () => { computerUseLiveStore.applyBinary(liveFrame(1)) })
    await settle()
    await endAs(reason)
    // Turned off and on again between two beats: no post was refused.
    await beat()
    expect(seen()).toEqual([ON_EARLIER, null])
    expect(badge()).toBeNull()
    expect(screen.getByTestId('cu-live-time')).toHaveTextContent(/^Last live picture /)
  })

  it.each(ENDED_OFF)('a turn that ended while its beats were refused for %s asks for nothing in its full-screen view', async (_reason, code) => {
    refuse(code)
    const { rerender } = await show()
    await act(async () => { pushRelayFrame() })
    await settle()
    expect(seen()).toEqual(SAYS[code].fresh)
    // Its beats stop with the turn, so nothing would tell it that the switch is on again.
    rerender(createElement(ComputerUseLiveCard, { sessionKey: RELAY_KEY, anchorKey: 'call:c1', anchorTs: null, running: false }))
    await settle()
    await act(async () => { screen.getByTestId('cu-live-expand').click() })
    await settle()
    expect(screen.getByTestId('cu-live-sheet')).toBeInTheDocument()
    expect(seen()).toEqual([null, null])
  })

  it.each(ENDED_OFF)('an answer to a post sent before %s was told does not take that line away', async (reason, code) => {
    vi.useFakeTimers({ toFake: ['setTimeout', 'clearTimeout'] })
    await show()
    await act(async () => { computerUseLiveStore.applyBinary(liveFrame(1)) })
    await settle()
    // The beat passes while both switches are on; the end overtakes its answer.
    const answer = holdAnswers()
    await beat()
    await endAs(reason)
    await answer()
    expect(seen()).toEqual(SAYS[code].kept)
    // The next beat is sent after it, so its answer does.
    await beat()
    expect(seen()).toEqual([ON_EARLIER, null])
  })

  it('an answered post leaves every other reason, and every other session, as told', () => {
    const store = new ComputerUseLiveStore()
    for (const reason of COMPUTER_USE_LIVE_REASONS) {
      store.applyEvent({ session_key: 'a', stream: 'st1', state: 'ended', reason })
      store.applyEvent({ session_key: 'b', stream: 'st1', state: 'ended', reason })
      store.switchesOn('a', store.told())
      expect(store.status('a')?.reason ?? null).toBe(['live_off', 'disabled', 'not_allowed'].includes(reason) ? null : reason)
      expect(store.status('b')?.reason).toBe(reason)
    }
  })

  // Every other reason comes with beats that are answered, so nothing takes it away, and
  // the gateway tells it again to a card that joins.
  it.each(COMPUTER_USE_LIVE_REASONS.filter(r => r !== 'live_off' && r !== 'disabled' && r !== 'not_allowed'))(
    'a stream that says %s says it after the next beat and to a card that mounts later', async reason => {
      vi.useFakeTimers({ toFake: ['setTimeout', 'clearTimeout'] })
      const tell = () => act(async () => { computerUseLiveStore.applyEvent({ session_key: LIVE_KEY, stream: 'st1', state: 'ended', reason }) })
      const { unmount } = await show()
      await act(async () => { computerUseLiveStore.applyBinary(liveFrame(1)) })
      await settle()
      await tell()
      const said = seen()
      expect(said[0] === null).toBe(reason === 'not_watched')
      await beat()
      expect(seen()).toEqual(said)
      unmount()
      await show()
      await tell()
      await act(async () => { pushRelayFrame() })
      await settle()
      // Waiting for the first screenshot or another chat, with a picture there: the same words.
      expect(seen()).toEqual(said)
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

  it('names the card\'s own client when it has one', async () => {
    const post = vi.fn(async () => new Response(JSON.stringify({ ok: true, session_key: LIVE_KEY, visible: true, heartbeat_s: 10 })))
    await endpoints(post).computerUseLiveVisibility(RELAY_KEY, false, `${TAB_ID}:2`)
    expect(post).toHaveBeenCalledWith('/api/computer-use/live/visibility', { session_key: RELAY_KEY, visible: false, client: `${TAB_ID}:2` })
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
