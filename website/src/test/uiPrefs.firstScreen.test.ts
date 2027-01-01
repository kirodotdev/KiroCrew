/**
 * uiPrefs — the backup makes no flush of its own while the page puts its first screen
 * together (`lib/firstScreen.ts`). A gateway still loading itself answers that screen's
 * reads and holds every other request, this PUT too, on one of the browser's six
 * connections.
 *
 * One topic of the suite `uiPrefs.test.ts` opens; the shared fixtures live in
 * `uiPrefsTestUtils.tsx`. Time moves only by fake timers.
 */
import { afterEach, beforeEach, expect, it, vi } from 'vitest'
import { beginFirstScreen, firstScreenOver, gatewayStarting, noteSocketSettled } from '../lib/firstScreen'
import { __resetUiPrefsSyncForTests, startUiPrefsSync } from '../lib/uiPrefs'
import { lastPatch, mockFetch, okJson } from './uiPrefsTestUtils'

type W = Window & { __mcShortList?: Promise<Response> }
const page = window as W

const puts = (spy: ReturnType<typeof mockFetch>) =>
  spy.mock.calls.filter((c) => (c[1] as RequestInit | undefined)?.method === 'PUT')
const keepalives = (spy: ReturnType<typeof mockFetch>) =>
  puts(spy).map((c) => (c[1] as RequestInit).keepalive)

/** A chat page whose list says that the gateway is still loading itself. */
async function loadWhileStarting(): Promise<void> {
  page.__mcShortList = Promise.resolve(new Response('{}', { headers: { 'X-Crew-Start': '1' } }))
  beginFirstScreen()
  await vi.advanceTimersByTimeAsync(0)
  expect(gatewayStarting()).toBe(true)
}

/** A chat page whose list has not answered yet. */
async function loadBeforeTheList(): Promise<void> {
  page.__mcShortList = new Promise<Response>(() => undefined)
  beginFirstScreen()
  await vi.advanceTimersByTimeAsync(0)
  expect([firstScreenOver(), gatewayStarting()]).toEqual([false, false])
}

beforeEach(() => {
  localStorage.clear()
  __resetUiPrefsSyncForTests()
  vi.useFakeTimers()
  window.history.replaceState(null, '', '/chat')
})

afterEach(() => {
  vi.useRealTimers()
  vi.restoreAllMocks()
  vi.unstubAllGlobals()
  __resetUiPrefsSyncForTests()
  delete page.__mcShortList
  window.history.replaceState(null, '', '/')
})

it('sends no flush while the gateway is still loading, and the changes once it is whole', async () => {
  localStorage.setItem('mc-font-family', '1.5')
  const spy = mockFetch(() => okJson({ prefs: {} }))
  await loadWhileStarting()
  startUiPrefsSync()
  localStorage.setItem('mc-agent-scene', 'true')
  window.dispatchEvent(new Event('mc-config-changed'))
  // Past the debounce and two polls.
  await vi.advanceTimersByTimeAsync(61_000)
  expect(puts(spy)).toEqual([])

  // The gateway is whole: it takes the page's socket.
  noteSocketSettled()
  await vi.advanceTimersByTimeAsync(2_000)
  expect(puts(spy)).toHaveLength(1)
  expect(lastPatch(spy)).toEqual({ 'mc-font-family': '1.5', 'mc-agent-scene': 'true' })
})

it('sends what a hidden page held at once when its first screen ends', async () => {
  localStorage.setItem('mc-font-family', '1.5')
  const spy = mockFetch(() => okJson({ prefs: {} }))
  await loadWhileStarting()
  startUiPrefsSync()
  vi.spyOn(document, 'visibilityState', 'get').mockReturnValue('hidden')
  document.dispatchEvent(new Event('visibilitychange'))
  await vi.advanceTimersByTimeAsync(0)
  expect(puts(spy)).toEqual([])

  // No timer: the browser may freeze a hidden page before one fires.
  noteSocketSettled()
  await vi.advanceTimersByTimeAsync(0)
  expect(keepalives(spy)).toEqual([true])
})

it.each([
  ['sends nothing from a page that leaves while the gateway is still loading', loadWhileStarting, []],
  ['still flushes a page that leaves before its list answers', loadBeforeTheList, [true]],
] as const)('%s', async (_name, load, expected) => {
  localStorage.setItem('mc-font-family', '1.5')
  const spy = mockFetch(() => okJson({ prefs: {} }))
  await load()
  startUiPrefsSync()
  window.dispatchEvent(new Event('pagehide'))
  await vi.advanceTimersByTimeAsync(0)
  expect(keepalives(spy)).toEqual(expected)
})
