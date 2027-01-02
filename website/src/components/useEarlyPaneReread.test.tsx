import { act, renderHook } from '@testing-library/react'
import type { ReactNode } from 'react'
import { Provider } from 'react-redux'
import { afterEach, beforeEach, expect, it, vi } from 'vitest'
import { takeEarlyChat, type EarlyChat } from '../api/earlyChat'
import { OLDER_PAGE_DEADLINE_MS } from '../store/chatSlice'
import { createTestStore } from '../test/helpers'

const { moved, reReadPane } = vi.hoisted(() => ({ moved: vi.fn(), reReadPane: vi.fn() }))
vi.mock('../api/client', () => ({ api: { chatSlotMoved: moved } }))
vi.mock('../hooks/useWebSocket', () => ({ reReadPane }))

import { useEarlyPaneReread } from './useEarlyPaneReread'

const SLOT = 'member-oncall'
/** The pane's page came from the request index.html made. */
const takeEarly = () => {
  (window as Window & { __mcFirstChat?: EarlyChat }).__mcFirstChat = { key: SLOT, query: 'q', answer: Promise.resolve(new Response('{}')) }
  void takeEarlyChat(SLOT, 'q')
}
const mount = (connected: boolean, loaded: boolean) => {
  const store = createTestStore()
  const wrapper = ({ children }: { children: ReactNode }) => <Provider store={store}>{children}</Provider>
  return renderHook((p: { connected: boolean; loaded: boolean }) => useEarlyPaneReread(SLOT, p.connected, p.loaded),
    { wrapper, initialProps: { connected, loaded } })
}

beforeEach(() => {
  moved.mockReset().mockResolvedValue(true)
  reReadPane.mockReset().mockResolvedValue(true)
})
afterEach(() => { vi.useRealTimers() })
const offline = () => Promise.reject(new TypeError('Failed to fetch'))
const wait = (ms: number) => act(async () => { await vi.advanceTimersByTimeAsync(ms) })

it('reads an early pane again once, when it is painted and the socket is open', async () => {
  takeEarly()
  const view = mount(false, false)
  view.rerender({ connected: true, loaded: false })
  expect(moved).not.toHaveBeenCalled()
  await act(async () => { view.rerender({ connected: true, loaded: true }) })
  expect(moved.mock.calls).toEqual([[SLOT, expect.any(AbortSignal)]])
  expect(reReadPane.mock.calls.map(call => call[1])).toEqual([SLOT])
  await act(async () => { view.rerender({ connected: false, loaded: true }) })
  await act(async () => { view.rerender({ connected: true, loaded: true }) })
  expect(moved).toHaveBeenCalledTimes(1)
})

it.each([
  ['the chat has not moved', () => Promise.resolve(false)],
  ['nobody answers', () => Promise.reject(new TypeError('Failed to fetch'))],
])('leaves the pane as it is when %s', async (_why, answer) => {
  moved.mockImplementation(answer)
  takeEarly()
  await act(async () => { mount(true, true) })
  expect(moved).toHaveBeenCalledTimes(1)
  expect(reReadPane).not.toHaveBeenCalled()
})

it('asks nothing for a pane whose page was read by the page itself', async () => {
  await act(async () => { mount(true, true) })
  expect(moved).not.toHaveBeenCalled()
})

it('tries a failed check again after 2 s, then 4 s, until one is done', async () => {
  vi.useFakeTimers()
  moved.mockImplementationOnce(offline).mockImplementationOnce(offline)
  takeEarly()
  const view = mount(true, true)
  await wait(0)
  expect(moved).toHaveBeenCalledTimes(1)
  await wait(1_999)
  expect(moved).toHaveBeenCalledTimes(1)
  await wait(1)
  expect(moved).toHaveBeenCalledTimes(2)
  await wait(3_999)
  expect(moved).toHaveBeenCalledTimes(2)
  await wait(1)
  expect(moved).toHaveBeenCalledTimes(3)
  expect(reReadPane).toHaveBeenCalledTimes(1)
  view.rerender({ connected: false, loaded: true })
  view.rerender({ connected: true, loaded: true })
  await wait(60_000)
  expect(moved).toHaveBeenCalledTimes(3)
})

it('ends a check whose answer never finishes, and tries it again', async () => {
  vi.useFakeTimers()
  moved.mockImplementationOnce((_slot: string, signal: AbortSignal) => new Promise((_, reject) => {
    signal.addEventListener('abort', () => reject(signal.reason))
  }))
  takeEarly()
  mount(true, true)
  await wait(OLDER_PAGE_DEADLINE_MS + 1_999)
  expect(moved).toHaveBeenCalledTimes(1)
  await wait(1)
  expect(moved).toHaveBeenCalledTimes(2)
  expect(reReadPane).toHaveBeenCalledTimes(1)
})

it('tries again when the newer page was not put up', async () => {
  vi.useFakeTimers()
  reReadPane.mockResolvedValueOnce(false)
  takeEarly()
  mount(true, true)
  await wait(2_000)
  expect(reReadPane).toHaveBeenCalledTimes(2)
  await wait(60_000)
  expect(reReadPane).toHaveBeenCalledTimes(2)
  // A second check would compare with the page the first one read, and say "not moved".
  expect(moved).toHaveBeenCalledTimes(1)
})

it.each([
  ['unmounted', (view: ReturnType<typeof mount>) => view.unmount()],
  ['disconnected', (view: ReturnType<typeof mount>) => view.rerender({ connected: false, loaded: true })],
])('stops trying once the pane is %s', async (_how, leave) => {
  vi.useFakeTimers()
  moved.mockImplementation(offline)
  takeEarly()
  const view = mount(true, true)
  await wait(0)
  leave(view)
  await wait(60_000)
  expect(moved).toHaveBeenCalledTimes(1)
})

it('runs one check at a time for a chat', async () => {
  let answer!: (moved: boolean) => void
  moved.mockImplementationOnce(() => new Promise<boolean>(resolve => { answer = resolve }))
  takeEarly()
  const view = mount(true, true)
  await act(async () => { view.rerender({ connected: false, loaded: true }) })
  await act(async () => { view.rerender({ connected: true, loaded: true }) })
  expect(moved).toHaveBeenCalledTimes(1)
  await act(async () => { answer(false) })
  expect(moved).toHaveBeenCalledTimes(1)
})
